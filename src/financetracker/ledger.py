"""Serviços do núcleo: contas, categorias e lançamentos.

Não conhece interface (CLI/TUI): recebe e devolve tipos simples, e sinaliza
problemas com LedgerError, cuja mensagem já é adequada para o usuário.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from .rules import Categorizer, register_hit
from .text import name_key

ACCOUNT_KINDS = {
    "corrente": "checking",
    "poupanca": "savings",
    "cartao": "credit_card",
    "investimento": "investment",
    "dinheiro": "cash",
}
ACCOUNT_KIND_LABELS = {v: k for k, v in ACCOUNT_KINDS.items()} | {
    "savings": "poupança",
    "credit_card": "cartão",
}

DEFAULT_ACCOUNT_KEY = "default_account_id"


class LedgerError(Exception):
    pass


@dataclass(frozen=True)
class Account:
    id: int
    name: str
    kind: str
    institution: str | None
    opening_balance_cents: int
    closing_day: int | None
    due_day: int | None
    archived: bool

    @property
    def kind_label(self) -> str:
        return ACCOUNT_KIND_LABELS.get(self.kind, self.kind)


@dataclass(frozen=True)
class Category:
    id: int
    name: str
    kind: str


@dataclass(frozen=True)
class Transaction:
    id: int
    account_id: int
    account_name: str
    date: date
    amount_cents: int
    description: str
    category_id: int | None
    category_name: str | None
    status: str
    source: str
    note: str | None
    category_source: str = "none"
    counterparty: str | None = None
    transfer_id: str | None = None
    recurrence_id: int | None = None
    installment_n: int | None = None
    installment_total: int | None = None


CATEGORY_KINDS = {"despesa": "expense", "receita": "income", "transferencia": "transfer"}
CATEGORY_KIND_LABELS = {"expense": "Despesas", "income": "Receitas", "transfer": "Transferências"}


# --------------------------------------------------------------------------- contas


def _account(row: sqlite3.Row) -> Account:
    return Account(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        institution=row["institution"],
        opening_balance_cents=row["opening_balance_cents"],
        closing_day=row["closing_day"],
        due_day=row["due_day"],
        archived=bool(row["archived"]),
    )


def create_account(
    conn: sqlite3.Connection,
    name: str,
    kind: str,
    *,
    institution: str | None = None,
    opening_balance_cents: int = 0,
    closing_day: int | None = None,
    due_day: int | None = None,
) -> Account:
    kind = ACCOUNT_KINDS.get(name_key(kind), kind)
    if kind not in ACCOUNT_KINDS.values():
        raise LedgerError(f"tipo de conta inválido: {kind!r} (use: {', '.join(ACCOUNT_KINDS)})")
    if kind != "credit_card" and (closing_day or due_day):
        raise LedgerError("dia de fechamento/vencimento só se aplica a cartão")
    if not name.strip():
        raise LedgerError("nome da conta vazio")
    try:
        cur = conn.execute(
            """INSERT INTO accounts
               (name, name_key, kind, institution, opening_balance_cents, closing_day, due_day)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                name.strip(),
                name_key(name),
                kind,
                institution,
                opening_balance_cents,
                closing_day,
                due_day,
            ),
        )
    except sqlite3.IntegrityError as exc:
        if "name_key" in str(exc):
            raise LedgerError(f"já existe uma conta chamada {name!r}") from None
        raise LedgerError(f"dados inválidos para a conta: {exc}") from None
    account = get_account(conn, cur.lastrowid)
    if get_setting(conn, DEFAULT_ACCOUNT_KEY) is None and kind != "investment":
        set_setting(conn, DEFAULT_ACCOUNT_KEY, str(account.id))
    return account


def get_account(conn: sqlite3.Connection, account_id: int) -> Account:
    row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if row is None:
        raise LedgerError(f"conta {account_id} não encontrada")
    return _account(row)


def list_accounts(conn: sqlite3.Connection, *, include_archived: bool = False) -> list[Account]:
    sql = "SELECT * FROM accounts"
    if not include_archived:
        sql += " WHERE archived = 0"
    return [_account(r) for r in conn.execute(sql + " ORDER BY kind, name")]


def find_account(conn: sqlite3.Connection, query: str | None) -> Account:
    """Conta por nome (exato ou prefixo único, sem acento) ou id; None = conta padrão."""
    if query is None:
        default = get_setting(conn, DEFAULT_ACCOUNT_KEY)
        if default is None:
            raise LedgerError("nenhuma conta padrão: crie uma com 'ft conta criar' ou use --conta")
        return get_account(conn, int(default))
    if query.isdigit():
        return get_account(conn, int(query))
    return _find_by_key(list_accounts(conn), query, "conta")


def rename_account(conn: sqlite3.Connection, query: str, new_name: str) -> Account:
    account = find_account(conn, query)
    if not new_name.strip():
        raise LedgerError("nome da conta vazio")
    try:
        conn.execute(
            "UPDATE accounts SET name = ?, name_key = ? WHERE id = ?",
            (new_name.strip(), name_key(new_name), account.id),
        )
    except sqlite3.IntegrityError:
        raise LedgerError(f"já existe uma conta chamada {new_name!r}") from None
    return get_account(conn, account.id)


def set_default_account(conn: sqlite3.Connection, query: str) -> Account:
    account = find_account(conn, query)
    set_setting(conn, DEFAULT_ACCOUNT_KEY, str(account.id))
    return account


def account_balances(
    conn: sqlite3.Connection, *, as_of: date | None = None
) -> list[tuple[Account, int]]:
    """Saldo de cada conta ativa = saldo inicial + lançamentos efetivados até a data."""
    as_of = as_of or date.today()
    rows = conn.execute(
        """SELECT account_id, SUM(amount_cents) AS total FROM transactions
           WHERE status = 'posted' AND date <= ? GROUP BY account_id""",
        (as_of.isoformat(),),
    ).fetchall()
    totals = {r["account_id"]: r["total"] for r in rows}
    return [(a, a.opening_balance_cents + totals.get(a.id, 0)) for a in list_accounts(conn)]


# --------------------------------------------------------------------------- categorias


def list_categories(conn: sqlite3.Connection, kind: str | None = None) -> list[Category]:
    sql, params = "SELECT id, name, kind FROM categories WHERE archived = 0", []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    return [
        Category(r["id"], r["name"], r["kind"])
        for r in conn.execute(sql + " ORDER BY kind, name", params)
    ]


def create_category(conn: sqlite3.Connection, name: str, kind: str = "expense") -> Category:
    kind = CATEGORY_KINDS.get(name_key(kind), kind)
    if kind not in CATEGORY_KINDS.values():
        raise LedgerError("tipo de categoria deve ser 'despesa', 'receita' ou 'transferencia'")
    try:
        cur = conn.execute(
            "INSERT INTO categories (name, name_key, kind) VALUES (?, ?, ?)",
            (name.strip(), name_key(name), kind),
        )
    except sqlite3.IntegrityError:
        raise LedgerError(f"já existe uma categoria chamada {name!r}") from None
    return Category(cur.lastrowid, name.strip(), kind)


def find_category(conn: sqlite3.Connection, query: str) -> Category:
    return _find_by_key(list_categories(conn), query, "categoria")


# --------------------------------------------------------------------------- lançamentos

_TX_SELECT = """
    SELECT t.*, a.name AS account_name, c.name AS category_name
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    LEFT JOIN categories c ON c.id = t.category_id
"""


def _transaction(row: sqlite3.Row) -> Transaction:
    return Transaction(
        id=row["id"],
        account_id=row["account_id"],
        account_name=row["account_name"],
        date=date.fromisoformat(row["date"]),
        amount_cents=row["amount_cents"],
        description=row["description"],
        category_id=row["category_id"],
        category_name=row["category_name"],
        status=row["status"],
        source=row["source"],
        note=row["note"],
        category_source=row["category_source"],
        counterparty=row["counterparty"],
        transfer_id=row["transfer_id"],
        recurrence_id=row["recurrence_id"],
        installment_n=row["installment_n"],
        installment_total=row["installment_total"],
    )


def add_transaction(
    conn: sqlite3.Connection,
    *,
    account: Account,
    when: date,
    amount_cents: int,
    description: str,
    category: Category | None = None,
    note: str | None = None,
) -> Transaction:
    if amount_cents == 0:
        raise LedgerError("o valor não pode ser zero")
    if not description.strip():
        raise LedgerError("descrição vazia")
    if category is not None:
        category_id, category_source = category.id, "manual"
    else:  # sem categoria explícita: tenta as regras
        result = Categorizer(conn).categorize(
            description=description, amount_cents=amount_cents, account_id=account.id
        )
        category_id, category_source = result.category_id, result.source
        register_hit(conn, result)
    cur = conn.execute(
        """INSERT INTO transactions
           (account_id, date, amount_cents, description, category_id, category_source, note)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            account.id,
            when.isoformat(),
            amount_cents,
            description.strip(),
            category_id,
            category_source,
            note,
        ),
    )
    return get_transaction(conn, cur.lastrowid)


def get_transaction(conn: sqlite3.Connection, tx_id: int) -> Transaction:
    row = conn.execute(_TX_SELECT + " WHERE t.id = ?", (tx_id,)).fetchone()
    if row is None:
        raise LedgerError(f"lançamento {tx_id} não encontrado")
    return _transaction(row)


def list_transactions(
    conn: sqlite3.Connection,
    *,
    account: Account | None = None,
    category: Category | None = None,
    start: date | None = None,
    end: date | None = None,
    search: str | None = None,
    uncategorized: bool = False,
    limit: int | None = 30,
) -> list[Transaction]:
    clauses, params = [], []
    if uncategorized:
        clauses.append("t.category_id IS NULL")
    if account:
        clauses.append("t.account_id = ?")
        params.append(account.id)
    if category:
        clauses.append("t.category_id = ?")
        params.append(category.id)
    if start:
        clauses.append("t.date >= ?")
        params.append(start.isoformat())
    if end:
        clauses.append("t.date <= ?")
        params.append(end.isoformat())
    if search:
        clauses.append("t.description LIKE ? ESCAPE '\\'")
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{escaped}%")
    sql = _TX_SELECT + (" WHERE " + " AND ".join(clauses) if clauses else "")
    sql += " ORDER BY t.date DESC, t.id DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return [_transaction(r) for r in conn.execute(sql, params)]


_UNSET = object()


def update_transaction(
    conn: sqlite3.Connection,
    tx_id: int,
    *,
    account: Account | None = None,
    when: date | None = None,
    amount_cents: int | None = None,
    description: str | None = None,
    category: Category | object | None = _UNSET,
    note: str | object | None = _UNSET,
) -> Transaction:
    get_transaction(conn, tx_id)  # garante que existe
    changes: dict[str, object] = {}
    if account is not None:
        changes["account_id"] = account.id
    if when is not None:
        changes["date"] = when.isoformat()
    if amount_cents is not None:
        if amount_cents == 0:
            raise LedgerError("o valor não pode ser zero")
        changes["amount_cents"] = amount_cents
    if description is not None:
        if not description.strip():
            raise LedgerError("descrição vazia")
        changes["description"] = description.strip()
    if category is not _UNSET:
        changes["category_id"] = category.id if category else None  # type: ignore[union-attr]
        changes["category_source"] = "manual" if category else "none"
    if note is not _UNSET:
        changes["note"] = note
    if changes:
        assignments = ", ".join(f"{col} = ?" for col in changes)
        conn.execute(
            f"UPDATE transactions SET {assignments}, updated_at = datetime('now') WHERE id = ?",
            [*changes.values(), tx_id],
        )
    return get_transaction(conn, tx_id)


def delete_transaction(conn: sqlite3.Connection, tx_id: int) -> Transaction:
    tx = get_transaction(conn, tx_id)
    if tx.transfer_id:  # a outra ponta deixa de ser transferência vinculada
        conn.execute(
            "UPDATE transactions SET transfer_id = NULL WHERE transfer_id = ? AND id <> ?",
            (tx.transfer_id, tx_id),
        )
    conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
    return tx


# --------------------------------------------------------------------------- utilitários


def get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _find_by_key(items, query: str, label: str):
    key = name_key(query)
    exact = [i for i in items if name_key(i.name) == key]
    if exact:
        return exact[0]
    prefix = [i for i in items if name_key(i.name).startswith(key)]
    if len(prefix) == 1:
        return prefix[0]
    if not prefix:
        raise LedgerError(f"{label} não encontrada: {query!r}")
    names = ", ".join(i.name for i in prefix)
    raise LedgerError(f"{label} ambígua: {query!r} pode ser {names}")
