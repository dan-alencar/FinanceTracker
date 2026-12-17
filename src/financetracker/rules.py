"""Categorização automática: regras do usuário > tradução da categoria do provedor > nada.

Lançamentos com categoria escolhida à mão (category_source = 'manual') nunca são
alterados por regras.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from .text import name_key

FIELDS = {"descricao": "description", "contraparte": "counterparty", "mcc": "mcc"}
FIELD_LABELS = {v: k for k, v in FIELDS.items()}
DIRECTIONS = {"any", "in", "out"}


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    id: int
    field: str
    match_type: str
    pattern: str
    direction: str
    account_id: int | None
    category_id: int
    category_name: str
    priority: int
    hits: int

    def matches(self, *, values: dict[str, str | None], amount_cents: int, account_id: int) -> bool:
        if self.account_id is not None and self.account_id != account_id:
            return False
        if self.direction == "in" and amount_cents < 0:
            return False
        if self.direction == "out" and amount_cents > 0:
            return False
        value = values.get(self.field)
        if not value:
            return False
        if self.match_type == "regex":
            return re.search(self.pattern, value, re.IGNORECASE) is not None
        return name_key(self.pattern) in name_key(value)


@dataclass(frozen=True)
class Categorization:
    category_id: int | None
    source: str  # 'rule' | 'provider' | 'none'
    rule_id: int | None = None


def _rule(row: sqlite3.Row) -> Rule:
    return Rule(
        id=row["id"],
        field=row["field"],
        match_type=row["match_type"],
        pattern=row["pattern"],
        direction=row["direction"],
        account_id=row["account_id"],
        category_id=row["category_id"],
        category_name=row["category_name"],
        priority=row["priority"],
        hits=row["hits"],
    )


def list_rules(conn: sqlite3.Connection) -> list[Rule]:
    rows = conn.execute(
        """SELECT r.*, c.name AS category_name FROM rules r
           JOIN categories c ON c.id = r.category_id
           ORDER BY r.priority, r.id DESC"""
    )
    return [_rule(r) for r in rows]


def create_rule(
    conn: sqlite3.Connection,
    pattern: str,
    category_id: int,
    *,
    field: str = "description",
    regex: bool = False,
    direction: str = "any",
    account_id: int | None = None,
    priority: int = 100,
) -> Rule:
    field = FIELDS.get(field, field)
    if field not in FIELDS.values():
        raise RuleError(f"campo inválido: {field!r} (use: {', '.join(FIELDS)})")
    if direction not in DIRECTIONS:
        raise RuleError(f"direção inválida: {direction!r}")
    if not pattern.strip():
        raise RuleError("padrão vazio")
    if regex:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise RuleError(f"expressão regular inválida: {exc}") from None
    cur = conn.execute(
        """INSERT INTO rules
           (field, match_type, pattern, direction, account_id, category_id, priority)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            field,
            "regex" if regex else "contains",
            pattern.strip(),
            direction,
            account_id,
            category_id,
            priority,
        ),
    )
    return next(r for r in list_rules(conn) if r.id == cur.lastrowid)


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> Rule:
    rule = next((r for r in list_rules(conn) if r.id == rule_id), None)
    if rule is None:
        raise RuleError(f"regra {rule_id} não encontrada")
    conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    return rule


class Categorizer:
    """Carrega regras e o mapa do provedor uma vez; use para muitos lançamentos."""

    def __init__(self, conn: sqlite3.Connection):
        self.rules = list_rules(conn)
        self.provider_map: dict[tuple[str, str], int | None] = {
            (r["provider"], r["code"]): r["category_id"]
            for r in conn.execute("SELECT provider, code, category_id FROM provider_category_map")
        }

    def provider_category(self, provider: str, code: str | None) -> int | None:
        """Mapeamento exato ou, na falta dele, o do grupo pai (19050001 -> 19050000 -> 19000000)."""
        if not code:
            return None
        candidates = [code]
        if len(code) == 8 and code.isdigit():
            candidates += [code[:6] + "00", code[:4] + "0000", code[:2] + "000000"]
        for candidate in candidates:
            if (provider, candidate) in self.provider_map:
                return self.provider_map[(provider, candidate)]
        return None

    def categorize(
        self,
        *,
        description: str,
        amount_cents: int,
        account_id: int,
        counterparty: str | None = None,
        mcc: str | None = None,
        provider: str | None = None,
        provider_category: str | None = None,
    ) -> Categorization:
        values = {"description": description, "counterparty": counterparty, "mcc": mcc}
        for rule in self.rules:
            if rule.matches(values=values, amount_cents=amount_cents, account_id=account_id):
                return Categorization(rule.category_id, "rule", rule.id)
        if provider:
            category_id = self.provider_category(provider, provider_category)
            if category_id is not None:
                return Categorization(category_id, "provider")
        return Categorization(None, "none")


def register_hit(conn: sqlite3.Connection, result: Categorization) -> None:
    if result.rule_id is not None:
        conn.execute("UPDATE rules SET hits = hits + 1 WHERE id = ?", (result.rule_id,))


def apply_rules(conn: sqlite3.Connection, *, only_uncategorized: bool = True) -> int:
    """Recategoriza lançamentos não manuais. Retorna quantos mudaram de categoria."""
    categorizer = Categorizer(conn)
    where = "category_source = 'none'" if only_uncategorized else "category_source <> 'manual'"
    rows = conn.execute(
        f"""SELECT t.id, t.description, t.amount_cents, t.account_id, t.counterparty, t.mcc,
                   t.source, t.provider_category, t.category_id
            FROM transactions t WHERE {where}"""
    ).fetchall()
    changed = 0
    conn.execute("BEGIN")
    try:
        for r in rows:
            result = categorizer.categorize(
                description=r["description"],
                amount_cents=r["amount_cents"],
                account_id=r["account_id"],
                counterparty=r["counterparty"],
                mcc=r["mcc"],
                provider=r["source"] if r["provider_category"] else None,
                provider_category=r["provider_category"],
            )
            if result.category_id != r["category_id"]:
                conn.execute(
                    """UPDATE transactions SET category_id = ?, category_source = ?,
                       updated_at = datetime('now') WHERE id = ?""",
                    (result.category_id, result.source, r["id"]),
                )
                register_hit(conn, result)
                changed += 1
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return changed
