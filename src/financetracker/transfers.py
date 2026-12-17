"""Transferências entre contas próprias: um par de lançamentos ligados por `transfer_id`.

Uma transferência não é gasto nem receita: as duas pontas recebem uma categoria do tipo
`transfer` (pagamento de fatura quando o destino é um cartão). Formas de criar:

- `transfer()`: lançamento manual das duas pontas (ex.: saque, aplicação em conta manual);
- `link()`: o usuário junta dois lançamentos já existentes;
- `auto_link()`: depois de importar/sincronizar, encontra pares óbvios (mesmo valor com sinal
  oposto, contas diferentes, datas próximas, ao menos uma ponta com cara de transferência)
  e só vincula quando o par é único dos dois lados.
"""

from __future__ import annotations

import sqlite3
import uuid
from dataclasses import dataclass
from datetime import date

from . import ledger
from .text import name_key

AUTO_MAX_DAYS = 3
# Categorias da Pluggy que indicam movimento entre contas próprias ou pagamento de fatura.
TRANSFER_PROVIDER_CODES = ("04000000", "05060000", "05100000")
# Trechos de descrição (sem acento, minúsculas) que denunciam pagamento de fatura.
BILL_PAYMENT_HINTS = ("pagamento de fatura", "pagamento recebido", "pagto fatura", "pag fatura")

BILL_PAYMENT = "pagamento de fatura"
BETWEEN_ACCOUNTS = "transferencia entre contas"


class TransferError(ledger.LedgerError):
    pass


@dataclass
class LinkReport:
    linked: int = 0
    bill_payments: int = 0
    ambiguous: int = 0


def _category(conn: sqlite3.Connection, key: str) -> ledger.Category:
    row = conn.execute(
        "SELECT id, name, kind FROM categories WHERE name_key = ?", (key,)
    ).fetchone()
    if row is None:  # o usuário pode ter apagado/renomeado: recria
        return ledger.create_category(conn, key.capitalize(), "transfer")
    return ledger.Category(row["id"], row["name"], row["kind"])


def _transfer_category(
    conn: sqlite3.Connection, out_account_id: int, in_account_id: int
) -> ledger.Category:
    kinds = {
        r["id"]: r["kind"]
        for r in conn.execute(
            "SELECT id, kind FROM accounts WHERE id IN (?, ?)", (out_account_id, in_account_id)
        )
    }
    key = BILL_PAYMENT if kinds.get(in_account_id) == "credit_card" else BETWEEN_ACCOUNTS
    return _category(conn, key)


def _set_pair(
    conn: sqlite3.Connection,
    out_id: int,
    in_id: int,
    category: ledger.Category,
    *,
    category_source: str,
    keep_manual: bool,
) -> str:
    transfer_id = uuid.uuid4().hex
    for tx_id in (out_id, in_id):
        clause = "" if not keep_manual else " AND category_source <> 'manual'"
        conn.execute(
            "UPDATE transactions SET transfer_id = ?, updated_at = datetime('now') WHERE id = ?",
            (transfer_id, tx_id),
        )
        conn.execute(
            "UPDATE transactions SET category_id = ?, category_source = ? WHERE id = ?" + clause,
            (category.id, category_source, tx_id),
        )
    return transfer_id


def transfer(
    conn: sqlite3.Connection,
    *,
    source: ledger.Account,
    target: ledger.Account,
    amount_cents: int,
    when: date,
    description: str | None = None,
) -> tuple[ledger.Transaction, ledger.Transaction]:
    """Lança as duas pontas de uma transferência manual."""
    if source.id == target.id:
        raise TransferError("origem e destino são a mesma conta")
    amount = abs(amount_cents)
    if amount == 0:
        raise TransferError("o valor não pode ser zero")
    category = _transfer_category(conn, source.id, target.id)
    desc = description or (
        f"Pagamento da fatura {target.name}"
        if target.kind == "credit_card"
        else f"Transferência {source.name} → {target.name}"
    )
    conn.execute("BEGIN")
    try:
        out_tx = ledger.add_transaction(
            conn,
            account=source,
            when=when,
            amount_cents=-amount,
            description=desc,
            category=category,
        )
        in_tx = ledger.add_transaction(
            conn,
            account=target,
            when=when,
            amount_cents=amount,
            description=desc,
            category=category,
        )
        _set_pair(conn, out_tx.id, in_tx.id, category, category_source="manual", keep_manual=False)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return ledger.get_transaction(conn, out_tx.id), ledger.get_transaction(conn, in_tx.id)


def link(conn: sqlite3.Connection, first_id: int, second_id: int) -> str:
    """Vincula dois lançamentos existentes como as pontas de uma transferência."""
    a, b = ledger.get_transaction(conn, first_id), ledger.get_transaction(conn, second_id)
    if a.account_id == b.account_id:
        raise TransferError("as duas pontas precisam estar em contas diferentes")
    if (a.amount_cents > 0) == (b.amount_cents > 0):
        raise TransferError("uma ponta deve ser saída e a outra entrada")
    for tx in (a, b):
        if tx.transfer_id:
            raise TransferError(f"#{tx.id} já está vinculado; use ft desvincular {tx.id}")
    out_tx, in_tx = (a, b) if a.amount_cents < 0 else (b, a)
    category = _transfer_category(conn, out_tx.account_id, in_tx.account_id)
    return _set_pair(
        conn, out_tx.id, in_tx.id, category, category_source="manual", keep_manual=False
    )


def unlink(conn: sqlite3.Connection, tx_id: int) -> int:
    """Desfaz o vínculo (as categorias voltam a ficar sem categoria). Devolve quantos mudaram."""
    tx = ledger.get_transaction(conn, tx_id)
    if not tx.transfer_id:
        raise TransferError(f"#{tx_id} não é uma transferência vinculada")
    return conn.execute(
        """UPDATE transactions SET transfer_id = NULL, category_id = NULL, category_source = 'none',
               updated_at = datetime('now') WHERE transfer_id = ?""",
        (tx.transfer_id,),
    ).rowcount


def _looks_like_transfer(row: sqlite3.Row) -> bool:
    if row["category_kind"] == "transfer":
        return True
    if (row["provider_category"] or "") in TRANSFER_PROVIDER_CODES:
        return True
    desc = name_key(row["description"])
    return any(h in desc for h in BILL_PAYMENT_HINTS)


def auto_link(conn: sqlite3.Connection, *, since: date | None = None) -> LinkReport:
    """Vincula pares óbvios ainda soltos. Nunca mexe em categoria escolhida à mão que não seja
    de transferência (o usuário decidiu que aquilo é gasto/receita)."""
    report = LinkReport()
    params: list = []
    where = "t.transfer_id IS NULL AND t.status <> 'projected'"
    if since:
        where += " AND t.date >= ?"
        params.append(since.isoformat())
    rows = conn.execute(
        f"""SELECT t.id, t.account_id, t.date, t.amount_cents, t.description, t.provider_category,
                   t.category_source, c.kind AS category_kind
            FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
            WHERE {where}""",
        params,
    ).fetchall()

    def blocked(r: sqlite3.Row) -> bool:
        return r["category_source"] == "manual" and r["category_kind"] != "transfer"

    outs = [r for r in rows if r["amount_cents"] < 0 and not blocked(r)]
    ins = [r for r in rows if r["amount_cents"] > 0 and not blocked(r)]
    by_amount: dict[int, list[sqlite3.Row]] = {}
    for r in ins:
        by_amount.setdefault(r["amount_cents"], []).append(r)

    def close(a: sqlite3.Row, b: sqlite3.Row) -> bool:
        da, db = date.fromisoformat(a["date"]), date.fromisoformat(b["date"])
        return a["account_id"] != b["account_id"] and abs((da - db).days) <= AUTO_MAX_DAYS

    candidates: dict[int, list[int]] = {}
    reverse: dict[int, list[int]] = {}
    for o in outs:
        for i in by_amount.get(-o["amount_cents"], []):
            if close(o, i) and (_looks_like_transfer(o) or _looks_like_transfer(i)):
                candidates.setdefault(o["id"], []).append(i["id"])
                reverse.setdefault(i["id"], []).append(o["id"])

    for out_id, in_ids in candidates.items():
        if len(in_ids) != 1 or len(reverse[in_ids[0]]) != 1:
            report.ambiguous += 1
            continue
        out_row = next(r for r in outs if r["id"] == out_id)
        in_row = next(r for r in ins if r["id"] == in_ids[0])
        category = _transfer_category(conn, out_row["account_id"], in_row["account_id"])
        _set_pair(conn, out_id, in_ids[0], category, category_source="rule", keep_manual=True)
        report.linked += 1
        if category.name == _category(conn, BILL_PAYMENT).name:
            report.bill_payments += 1
    return report
