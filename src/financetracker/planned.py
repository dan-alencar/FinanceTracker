"""Gastos e entradas planejados: pontuais, cadastrados antes de acontecer.

Ex.: IPVA R$ 1.200 em 15/01, viagem R$ 3.000 em março, um reembolso que vai entrar. Entram
na projeção de saldo na data prevista (atrasados caem hoje) e não mexem no limite do cartão.
Quando o lançamento real aparece (valor parecido, perto da data e, se houver, com o padrão na
descrição), `match` o liga ao planejado, que sai da projeção. Dá para desfazer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from . import ledger
from .text import name_key

MATCH_WINDOW_DAYS = 10


class PlannedError(ValueError):
    pass


@dataclass(frozen=True)
class Planned:
    id: int
    description: str
    amount_cents: int
    due_date: date
    account_id: int | None
    category_id: int | None
    pattern: str | None
    tolerance_pct: int
    transaction_id: int | None
    done: bool


def _row(r: sqlite3.Row) -> Planned:
    return Planned(
        id=r["id"],
        description=r["description"],
        amount_cents=r["amount_cents"],
        due_date=date.fromisoformat(r["due_date"]),
        account_id=r["account_id"],
        category_id=r["category_id"],
        pattern=r["match_pattern"],
        tolerance_pct=r["tolerance_pct"],
        transaction_id=r["transaction_id"],
        done=bool(r["done"]),
    )


def create(
    conn: sqlite3.Connection,
    *,
    description: str,
    amount_cents: int,
    due: date,
    account: ledger.Account | None = None,
    category: ledger.Category | None = None,
    pattern: str | None = None,
    tolerance_pct: int = 15,
) -> Planned:
    if not description.strip():
        raise PlannedError("descrição vazia")
    if amount_cents == 0:
        raise PlannedError("o valor não pode ser zero")
    if not 0 <= tolerance_pct <= 100:
        raise PlannedError("tolerância entre 0 e 100%")
    key = name_key(pattern) if pattern else None
    cur = conn.execute(
        "INSERT INTO planned (description, amount_cents, due_date, account_id, category_id, "
        "match_pattern, tolerance_pct) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            description.strip(),
            amount_cents,
            due.isoformat(),
            account.id if account else None,
            category.id if category else None,
            key or None,
            tolerance_pct,
        ),
    )
    return get(conn, cur.lastrowid)


def get(conn: sqlite3.Connection, planned_id: int) -> Planned:
    r = conn.execute("SELECT * FROM planned WHERE id = ?", (planned_id,)).fetchone()
    if r is None:
        raise PlannedError(f"planejado {planned_id} não existe")
    return _row(r)


def list_all(conn: sqlite3.Connection, *, include_done: bool = False) -> list[Planned]:
    sql = "SELECT * FROM planned" + ("" if include_done else " WHERE done = 0")
    return [_row(r) for r in conn.execute(sql + " ORDER BY due_date, id")]


def delete(conn: sqlite3.Connection, planned_id: int) -> Planned:
    p = get(conn, planned_id)
    conn.execute("DELETE FROM planned WHERE id = ?", (p.id,))
    return p


def mark_done(
    conn: sqlite3.Connection, planned_id: int, transaction_id: int | None = None
) -> Planned:
    p = get(conn, planned_id)
    if transaction_id is not None:
        ledger.get_transaction(conn, transaction_id)  # valida
    conn.execute(
        "UPDATE planned SET done = 1, transaction_id = ? WHERE id = ?", (transaction_id, p.id)
    )
    return get(conn, p.id)


def undo(conn: sqlite3.Connection, planned_id: int) -> Planned:
    """Volta a ficar pendente (ex.: o app ligou ao lançamento errado). Não religa sozinho
    ao mesmo lançamento."""
    p = get(conn, planned_id)
    conn.execute("UPDATE planned SET done = 0, transaction_id = NULL WHERE id = ?", (p.id,))
    if p.transaction_id:
        _remember_rejected(conn, p.id, p.transaction_id)
    return get(conn, p.id)


def _rejected(conn: sqlite3.Connection) -> set[tuple[int, int]]:
    raw = ledger.get_setting(conn, "planejados_rejeitados") or ""
    return {tuple(int(x) for x in pair.split(":")) for pair in raw.split(",") if pair}


def _remember_rejected(conn: sqlite3.Connection, planned_id: int, tx_id: int) -> None:
    pairs = _rejected(conn) | {(planned_id, tx_id)}
    ledger.set_setting(
        conn, "planejados_rejeitados", ",".join(f"{a}:{b}" for a, b in sorted(pairs))
    )


def _amount_ok(p: Planned, cents: int) -> bool:
    if (cents > 0) != (p.amount_cents > 0):
        return False
    return abs(abs(cents) - abs(p.amount_cents)) <= abs(p.amount_cents) * p.tolerance_pct / 100


def match(conn: sqlite3.Connection, *, today: date | None = None) -> list[Planned]:
    """Liga planejados pendentes ao lançamento real. Devolve os que foram realizados agora."""
    today = today or date.today()
    used = {
        r[0]
        for r in conn.execute("SELECT transaction_id FROM planned WHERE transaction_id IS NOT NULL")
    }
    rejected = _rejected(conn)
    default = ledger.get_setting(conn, ledger.DEFAULT_ACCOUNT_KEY)
    done: list[Planned] = []
    for p in list_all(conn):
        window = timedelta(days=MATCH_WINDOW_DAYS)
        if p.due_date - window > today:
            continue  # ainda longe da data
        account_id = p.account_id or (int(default) if default else None)
        params: list = [(p.due_date - window).isoformat(), (p.due_date + window).isoformat()]
        where = (
            "date BETWEEN ? AND ? AND status IN ('posted', 'pending') "
            "AND transfer_id IS NULL AND recurrence_id IS NULL"
        )
        if account_id:
            where += " AND account_id = ?"
            params.append(account_id)
        candidates = [
            r
            for r in conn.execute(
                f"SELECT id, date, amount_cents, description, counterparty FROM transactions "
                f"WHERE {where}",
                params,
            )
            if r["id"] not in used
            and (p.id, r["id"]) not in rejected
            and _amount_ok(p, r["amount_cents"])
            and (
                p.pattern is None
                or p.pattern in name_key(f"{r['description']} {r['counterparty'] or ''}")
            )
        ]
        if not candidates:
            continue
        best = min(
            candidates,
            key=lambda r: (
                abs((date.fromisoformat(r["date"]) - p.due_date).days),
                abs(abs(r["amount_cents"]) - abs(p.amount_cents)),
            ),
        )
        used.add(best["id"])
        if p.category_id:
            conn.execute(
                "UPDATE transactions SET category_id = ?, category_source = 'rule' "
                "WHERE id = ? AND category_source IN ('none', 'provider')",
                (p.category_id, best["id"]),
            )
        done.append(mark_done(conn, p.id, best["id"]))
    return done
