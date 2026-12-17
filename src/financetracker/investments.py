"""Investimentos: contas do tipo `investment`, atualizadas pelo valor de mercado.

Aportes e resgates são transferências (conta corrente ⇄ investimento). Quando o usuário
informa o valor atual (`update_value`), a diferença para o saldo do app vira um lançamento de
"Rendimentos" (ou perda): assim todos os saldos seguem vindo do livro-razão e o histórico
de valores fica em `balance_snapshots`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from . import ledger


class InvestmentError(ledger.LedgerError):
    pass


@dataclass
class InvestmentStatus:
    account: ledger.Account
    balance_cents: int
    contributed_cents: int  # aportes - resgates (transferências)
    yield_cents: int  # rendimentos lançados
    last_update: date | None

    @property
    def yield_pct(self) -> float | None:
        if self.contributed_cents <= 0:
            return None
        return 100 * self.yield_cents / self.contributed_cents


def _yield_category(conn: sqlite3.Connection) -> ledger.Category:
    return ledger.find_category(conn, "rendimentos")


def update_value(
    conn: sqlite3.Connection, account: ledger.Account, value_cents: int, when: date
) -> ledger.Transaction | None:
    """Registra o valor atual do investimento. Devolve o lançamento de ajuste (ou None)."""
    if account.kind != "investment":
        raise InvestmentError(f"{account.name} não é uma conta de investimento")
    if value_cents < 0:
        raise InvestmentError("valor de mercado não pode ser negativo")
    balance = dict((a.id, b) for a, b in ledger.account_balances(conn, as_of=when))[account.id]
    diff = value_cents - balance
    conn.execute(
        "INSERT INTO balance_snapshots (account_id, taken_at, balance_cents, computed_cents) "
        "VALUES (?, ?, ?, ?)",
        (account.id, when.isoformat(), value_cents, balance),
    )
    if diff == 0:
        return None
    return ledger.add_transaction(
        conn,
        account=account,
        when=when,
        amount_cents=diff,
        description="Rendimento" if diff > 0 else "Desvalorização",
        category=_yield_category(conn),
    )


def status(conn: sqlite3.Connection, *, today: date | None = None) -> list[InvestmentStatus]:
    today = today or date.today()
    yield_cat = _yield_category(conn)
    out = []
    for account, balance in ledger.account_balances(conn, as_of=today):
        if account.kind != "investment":
            continue
        contributed = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions "
            "WHERE account_id = ? AND transfer_id IS NOT NULL AND status = 'posted'",
            (account.id,),
        ).fetchone()[0]
        yielded = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions "
            "WHERE account_id = ? AND category_id = ? AND status = 'posted'",
            (account.id, yield_cat.id),
        ).fetchone()[0]
        last = conn.execute(
            "SELECT MAX(taken_at) FROM balance_snapshots WHERE account_id = ?", (account.id,)
        ).fetchone()[0]
        out.append(
            InvestmentStatus(
                account=account,
                balance_cents=balance,
                contributed_cents=contributed + account.opening_balance_cents,
                yield_cents=yielded,
                last_update=date.fromisoformat(last[:10]) if last else None,
            )
        )
    return out


def auto_invested(conn: sqlite3.Connection) -> list[tuple[str, int, str]]:
    """Valor em 'caixinhas' informado pela Pluggy na última sincronização de cada conta."""
    return [
        (r["name"], r["invested_cents"], r["taken_at"])
        for r in conn.execute(
            """SELECT a.name, s.invested_cents, s.taken_at FROM balance_snapshots s
               JOIN accounts a ON a.id = s.account_id
               WHERE s.invested_cents IS NOT NULL AND s.id = (
                   SELECT MAX(id) FROM balance_snapshots WHERE account_id = s.account_id
                   AND invested_cents IS NOT NULL)"""
        )
    ]
