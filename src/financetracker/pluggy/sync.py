"""`ft sync`: puxa contas, transações e faturas da Pluggy e grava pelo pipeline comum.

Idempotente: rodar de novo só atualiza o que mudou. Cada conta é gravada atomicamente
pelo pipeline; faturas, vínculos e limpeza de pendentes logo em seguida.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from .. import ledger
from ..importing import ParsedStatement, import_statement
from ..reconcile import ReconcileReport, reconcile
from ..text import name_key
from .client import UUID_RE, PluggyClient, PluggyError
from .mapping import (
    account_balance_cents,
    bill_to_row,
    calendar_date,
    card_extras,
    is_credit_account,
    local_date,
    to_cents,
    transaction_to_imported,
)

FIRST_SYNC_DAYS = 365
OVERLAP_DAYS = 35  # pendentes podem mudar por semanas; re-busca essa janela a cada sync
CONSENT_WARNING_DAYS = 30
_SUBTYPE_KIND = {
    "CHECKING_ACCOUNT": "checking",
    "SAVINGS_ACCOUNT": "savings",
    "CREDIT_CARD": "credit_card",
}


@dataclass
class AccountSync:
    name: str
    kind: str
    created: bool = False
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    removed_pending: int = 0
    uncategorized: int = 0
    bills: int = 0
    bank_balance_cents: int | None = None
    app_balance_cents: int | None = None
    invested_cents: int | None = None

    @property
    def balance_diff_cents(self) -> int | None:
        if self.bank_balance_cents is None or self.app_balance_cents is None:
            return None
        return self.bank_balance_cents - self.app_balance_cents


@dataclass
class ItemSync:
    item_id: str
    label: str | None
    status: str | None = None
    consent_expires_at: str | None = None
    error: str | None = None
    date_from: date | None = None
    accounts: list[AccountSync] = field(default_factory=list)

    def consent_days_left(self, today: date | None = None) -> int | None:
        if not self.consent_expires_at:
            return None
        return (local_date(self.consent_expires_at) - (today or date.today())).days


@dataclass
class SyncReport:
    items: list[ItemSync] = field(default_factory=list)
    reconcile: ReconcileReport | None = None

    @property
    def ok(self) -> bool:
        return all(i.error is None for i in self.items)


# --------------------------------------------------------------------------- itens


def add_item(conn: sqlite3.Connection, item_id: str, label: str | None = None) -> None:
    item_id = item_id.strip()
    if not UUID_RE.match(item_id):
        raise PluggyError(f"Item ID inválido: {item_id!r} (copie o UUID da conexão MeuPluggy)")
    conn.execute(
        "INSERT INTO pluggy_items (item_id, label) VALUES (?, ?) "
        "ON CONFLICT (item_id) DO UPDATE SET label = COALESCE(excluded.label, label)",
        (item_id, label),
    )


def remove_item(conn: sqlite3.Connection, item_id: str) -> None:
    linked = conn.execute(
        "SELECT COUNT(*) FROM accounts WHERE pluggy_item_id = ?", (item_id,)
    ).fetchone()[0]
    if linked:
        conn.execute(
            "UPDATE accounts SET pluggy_item_id = NULL WHERE pluggy_item_id = ?", (item_id,)
        )
    if conn.execute("DELETE FROM pluggy_items WHERE item_id = ?", (item_id,)).rowcount == 0:
        raise PluggyError(f"conexão {item_id} não cadastrada")


def list_items(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM pluggy_items ORDER BY created_at").fetchall()


# --------------------------------------------------------------------------- sync


def sync_all(
    conn: sqlite3.Connection,
    client: PluggyClient,
    *,
    days: int | None = None,
    today: date | None = None,
) -> SyncReport:
    today = today or date.today()
    report = SyncReport()
    items = list_items(conn)
    if not items:
        raise PluggyError("nenhuma conexão cadastrada: use 'ft pluggy adicionar ITEM_ID'")
    for row in items:
        item_sync = ItemSync(item_id=row["item_id"], label=row["label"])
        report.items.append(item_sync)
        try:
            _sync_item(conn, client, row, item_sync, days=days, today=today)
            conn.execute(
                "UPDATE pluggy_items SET last_sync_at = ?, last_sync_error = NULL "
                "WHERE item_id = ?",
                (datetime.now(UTC).isoformat(timespec="seconds"), row["item_id"]),
            )
        except PluggyError as exc:
            item_sync.error = str(exc)
            conn.execute(
                "UPDATE pluggy_items SET last_sync_error = ? WHERE item_id = ?",
                (str(exc), row["item_id"]),
            )
    report.reconcile = reconcile(conn, today=today)
    return report


def _window_start(row: sqlite3.Row, days: int | None, today: date) -> date:
    if days is not None:
        return today - timedelta(days=days)
    if row["last_sync_at"]:
        last = local_date(row["last_sync_at"])
        return min(last, today) - timedelta(days=OVERLAP_DAYS)
    return today - timedelta(days=FIRST_SYNC_DAYS)


def _sync_item(
    conn: sqlite3.Connection,
    client: PluggyClient,
    row: sqlite3.Row,
    item_sync: ItemSync,
    *,
    days: int | None,
    today: date,
) -> None:
    item = client.get_item(row["item_id"])
    item_sync.status = item.get("status")
    item_sync.consent_expires_at = item.get("consentExpiresAt")
    conn.execute(
        """UPDATE pluggy_items SET status = ?, consent_expires_at = ?, provider_updated_at = ?
           WHERE item_id = ?""",
        (
            item.get("status"),
            item.get("consentExpiresAt"),
            item.get("lastUpdatedAt"),
            row["item_id"],
        ),
    )
    if item.get("status") in {"LOGIN_ERROR", "OUTDATED"}:
        raise PluggyError(
            f"conexão {item.get('status')}: o consentimento pode ter expirado. "
            "Reconecte o banco em https://meu.pluggy.ai e rode ft sync de novo."
        )

    date_from = _window_start(row, days, today)
    item_sync.date_from = date_from
    for p_account in client.list_accounts(row["item_id"]):
        item_sync.accounts.append(
            _sync_account(conn, client, row["item_id"], p_account, date_from, today, row["label"])
        )


def _account_name(p_account: dict, kind: str, label: str | None) -> str:
    """Nome curto para conta nova: o apelido da conexão ("Nubank", "Cartão Nubank"); sem
    apelido, o nome comercial do banco (às vezes longo, como a razão social)."""
    if label:
        if kind == "credit_card":
            return f"Cartão {label}"
        if kind == "savings":
            return f"{label} poupança"
        return label
    base = (p_account.get("marketingName") or p_account.get("name") or "Conta").strip()
    if kind == "credit_card" and "cart" not in name_key(base):
        base = f"Cartão {base}"
    return base


def _link_account(
    conn: sqlite3.Connection, item_id: str, p_account: dict, label: str | None = None
) -> tuple[ledger.Account, bool]:
    found = conn.execute(
        "SELECT id FROM accounts WHERE external_id = ?", (p_account["id"],)
    ).fetchone()
    if found:
        return ledger.get_account(conn, found["id"]), False
    kind = _SUBTYPE_KIND.get(p_account.get("subtype") or "", "checking")
    base = _account_name(p_account, kind, label)
    name, n = base, 2
    existing = {name_key(a.name) for a in ledger.list_accounts(conn, include_archived=True)}
    while name_key(name) in existing:
        name, n = f"{base} ({n})", n + 1
    account = ledger.create_account(conn, name, kind)
    conn.execute(
        "UPDATE accounts SET external_id = ?, pluggy_item_id = ? WHERE id = ?",
        (p_account["id"], item_id, account.id),
    )
    return ledger.get_account(conn, account.id), True


def _sync_account(
    conn: sqlite3.Connection,
    client: PluggyClient,
    item_id: str,
    p_account: dict,
    date_from: date,
    today: date,
    label: str | None = None,
) -> AccountSync:
    account, created = _link_account(conn, item_id, p_account, label)
    credit = is_credit_account(p_account)
    out = AccountSync(name=account.name, kind=account.kind_label, created=created)

    raw_txs = list(
        client.iter_transactions(p_account["id"], date_from.isoformat(), today.isoformat())
    )
    statement = ParsedStatement(
        format="pluggy",
        transactions=[transaction_to_imported(t, credit=credit) for t in raw_txs],
        is_credit_card=credit,
    )
    result = import_statement(
        conn, account, statement, source="pluggy", provider="pluggy", update_existing=True
    )
    out.inserted, out.updated, out.unchanged = result.inserted, result.updated, result.duplicates
    out.uncategorized = result.uncategorized

    conn.execute("BEGIN")
    try:
        if credit:
            out.bills = _sync_bills(conn, client, account, p_account)
            _link_card_fields(conn, raw_txs, result.ids)
        fetched_ids = {t["id"] for t in raw_txs}
        out.removed_pending = _drop_stale_pending(conn, account, fetched_ids, date_from, today)
        out.bank_balance_cents = account_balance_cents(p_account)
        bank_data = p_account.get("bankData") or {}
        if bank_data.get("automaticallyInvestedBalance") is not None:
            out.invested_cents = to_cents(bank_data["automaticallyInvestedBalance"])
        _reconcile_opening_balance(conn, account, out, created=created, credit=credit)
        conn.execute(
            """INSERT INTO balance_snapshots
               (account_id, balance_cents, invested_cents, computed_cents)
               VALUES (?, ?, ?, ?)""",
            (account.id, out.bank_balance_cents, out.invested_cents, out.app_balance_cents),
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return out


def _app_balance(conn: sqlite3.Connection, account_id: int) -> int:
    row = conn.execute(
        """SELECT a.opening_balance_cents + COALESCE(SUM(t.amount_cents), 0)
           FROM accounts a LEFT JOIN transactions t
             ON t.account_id = a.id AND t.status = 'posted'
           WHERE a.id = ?""",
        (account_id,),
    ).fetchone()
    return row[0]


def _reconcile_opening_balance(
    conn: sqlite3.Connection,
    account: ledger.Account,
    out: AccountSync,
    *,
    created: bool,
    credit: bool,
) -> None:
    """Conta nova: saldo inicial = saldo do banco - lançamentos importados, para bater de saída.

    Cartão: ajustado a cada sync, porque o histórico de 1 ano não contém a dívida
    anterior (parcelas antigas, saldo rolado); o banco é a fonte da verdade da dívida.
    Conta corrente: depois da criação, divergências são apenas reportadas.
    """
    computed = _app_balance(conn, account.id)
    if out.bank_balance_cents is not None and (created or credit):
        opening = account.opening_balance_cents + (out.bank_balance_cents - computed)
        conn.execute(
            "UPDATE accounts SET opening_balance_cents = ? WHERE id = ?", (opening, account.id)
        )
        computed = _app_balance(conn, account.id)
    out.app_balance_cents = computed


def _sync_bills(
    conn: sqlite3.Connection, client: PluggyClient, account: ledger.Account, p_account: dict
) -> int:
    bills = client.list_bills(p_account["id"])
    for bill in bills:
        b = bill_to_row(bill)
        conn.execute(
            """INSERT INTO card_bills (account_id, external_id, closing_date, due_date,
                   total_cents, minimum_cents, charges_cents, paid_cents)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (external_id) DO UPDATE SET
                   closing_date = excluded.closing_date, due_date = excluded.due_date,
                   total_cents = excluded.total_cents, minimum_cents = excluded.minimum_cents,
                   charges_cents = excluded.charges_cents, paid_cents = excluded.paid_cents,
                   updated_at = datetime('now')""",
            (
                account.id,
                b["external_id"],
                b["closing_date"],
                b["due_date"],
                b["total_cents"],
                b["minimum_cents"],
                b["charges_cents"],
                b["paid_cents"],
            ),
        )
    if bills and (account.closing_day is None or account.due_day is None):
        latest = max(bills, key=lambda b: b["dueDate"])
        conn.execute(
            "UPDATE accounts SET closing_day = COALESCE(closing_day, ?), "
            "due_day = COALESCE(due_day, ?) WHERE id = ?",
            (calendar_date(latest["billClosingDate"]).day, _usual_due_day(bills), account.id),
        )
    return len(bills)


def _usual_due_day(bills: list[dict]) -> int:
    """Vencimento mais frequente (o banco adia para dia útil em alguns meses)."""
    days = [calendar_date(b["dueDate"]).day for b in bills]
    return max(set(days), key=days.count)


def _link_card_fields(conn: sqlite3.Connection, raw_txs: list[dict], ids: dict[str, int]) -> None:
    bill_ids = {
        r["external_id"]: r["id"] for r in conn.execute("SELECT id, external_id FROM card_bills")
    }
    for tx in raw_txs:
        tx_id = ids.get(tx["id"])
        if tx_id is None:
            continue
        extras = card_extras(tx)
        conn.execute(
            """UPDATE transactions SET bill_id = ?, installment_n = ?, installment_total = ?,
                   purchase_date = ? WHERE id = ?""",
            (
                bill_ids.get(extras["bill_external_id"]),
                extras["installment_n"],
                extras["installment_total"],
                extras["purchase_date"],
                tx_id,
            ),
        )


def _drop_stale_pending(
    conn: sqlite3.Connection,
    account: ledger.Account,
    fetched_ids: set[str],
    date_from: date,
    today: date,
) -> int:
    """Pendentes que a Pluggy não devolve mais na janela foram substituídas (trocaram de id
    ao efetivar) ou canceladas: apaga, levando a categoria manual para a substituta."""
    stale = conn.execute(
        """SELECT * FROM transactions WHERE account_id = ? AND source = 'pluggy'
           AND status = 'pending' AND date BETWEEN ? AND ?""",
        (account.id, date_from.isoformat(), today.isoformat()),
    ).fetchall()
    removed = 0
    for row in stale:
        if row["external_id"] in fetched_ids:
            continue
        if row["category_source"] == "manual" or row["note"]:
            successor = conn.execute(
                """SELECT id FROM transactions WHERE account_id = ? AND source = 'pluggy'
                   AND id <> ? AND amount_cents = ? AND category_source <> 'manual'
                   AND ABS(julianday(date) - julianday(?)) <= 5
                   ORDER BY ABS(julianday(date) - julianday(?)) LIMIT 1""",
                (account.id, row["id"], row["amount_cents"], row["date"], row["date"]),
            ).fetchone()
            if successor:
                conn.execute(
                    """UPDATE transactions SET category_id = ?, category_source = ?,
                           note = COALESCE(note, ?) WHERE id = ?""",
                    (row["category_id"], row["category_source"], row["note"], successor["id"]),
                )
        ledger.delete_transaction(conn, row["id"])  # solta a outra ponta, se for transferência
        removed += 1
    return removed
