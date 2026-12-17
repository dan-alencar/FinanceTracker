"""Parcelas futuras e faturas previstas do cartão.

As parcelas futuras não são gravadas: são derivadas, a cada consulta, da parcela mais recente
conhecida de cada compra (n de N). Quando a parcela seguinte chega pela Pluggy/extrato, a
projeção encolhe sozinha; não há nada a conciliar nem a apagar.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from .dates import add_months
from .text import name_key

# "Loja 2/10", "Loja - Parcela 2/10", "Loja PARC 02/10"
_INSTALLMENT_SUFFIX = re.compile(
    r"[\s\-\u2013]*(?:parcela|parc\.?)?\s*\d{1,2}\s*/\s*\d{1,2}\s*$", re.I
)


@dataclass(frozen=True)
class FutureInstallment:
    account_id: int
    date: date  # data prevista do lançamento da parcela
    amount_cents: int
    description: str
    n: int
    total: int


@dataclass
class BillForecast:
    account_id: int
    due_date: date
    closing_date: date
    installments_cents: int = 0
    installments: int = 0
    pending_cents: int = 0  # compras pendentes (fatura aberta)
    pending: int = 0
    posted_cents: int = 0  # já efetivadas no período aberto (lançamento manual, OFX)
    posted: int = 0
    recurring_cents: int = 0  # parte de pendentes/efetivadas ligada a recorrências

    @property
    def total_cents(self) -> int:
        return self.installments_cents + self.pending_cents + self.posted_cents


def base_description(description: str) -> str:
    return _INSTALLMENT_SUFFIX.sub("", description).strip()


STALE_DAYS = 45  # parcela seguinte que não chegou nesse prazo: compra antecipada/estornada


def future_installments(
    conn: sqlite3.Connection, *, account_id: int | None = None, today: date | None = None
) -> list[FutureInstallment]:
    today = today or date.today()
    params: list = []
    where = "installment_total > 1 AND installment_n IS NOT NULL AND status <> 'projected'"
    if account_id is not None:
        where += " AND account_id = ?"
        params.append(account_id)
    groups: dict[tuple, sqlite3.Row] = {}
    for r in conn.execute(
        f"""SELECT account_id, date, amount_cents, description, installment_n, installment_total,
                   purchase_date FROM transactions WHERE {where}""",
        params,
    ):
        key = (
            r["account_id"],
            r["purchase_date"] or "",
            r["installment_total"],
            name_key(base_description(r["description"])),
        )
        if key not in groups or r["installment_n"] > groups[key]["installment_n"]:
            groups[key] = r
    out = []
    for r in groups.values():
        last_date = date.fromisoformat(r["date"])
        if (today - last_date).days > STALE_DAYS:
            continue
        for k in range(r["installment_n"] + 1, r["installment_total"] + 1):
            out.append(
                FutureInstallment(
                    account_id=r["account_id"],
                    date=add_months(last_date, k - r["installment_n"]),
                    amount_cents=r["amount_cents"],
                    description=base_description(r["description"]),
                    n=k,
                    total=r["installment_total"],
                )
            )
    out.sort(key=lambda f: (f.date, f.description))
    return out


def bill_dates(closing_day: int, due_day: int, when: date) -> tuple[date, date]:
    """Fechamento e vencimento da fatura em que cai uma compra feita em `when`.
    Compra no dia do fechamento (ou depois) vai para a fatura seguinte."""
    closing = add_months(when.replace(day=1), 0, day=closing_day)
    if when >= closing:
        closing = add_months(closing.replace(day=1), 1, day=closing_day)
    due_offset = 0 if due_day > closing_day else 1
    due = add_months(closing.replace(day=1), due_offset, day=due_day)
    return closing, due


def bill_forecasts(
    conn: sqlite3.Connection, *, today: date | None = None, months: int = 12
) -> list[BillForecast]:
    """Faturas previstas por cartão: fatura aberta (pendentes) + parcelas futuras."""
    today = today or date.today()
    cards = conn.execute(
        "SELECT id, closing_day, due_day FROM accounts WHERE kind = 'credit_card' AND archived = 0"
    ).fetchall()
    forecasts: dict[tuple[int, date], BillForecast] = {}
    horizon = add_months(today, months)

    def bucket(card: sqlite3.Row, when: date) -> BillForecast | None:
        if not card["closing_day"] or not card["due_day"]:
            return None
        closing, due = bill_dates(card["closing_day"], card["due_day"], when)
        if closing <= today:  # fatura já fechou: o que ainda não entrou vai para a aberta
            closing, due = bill_dates(card["closing_day"], card["due_day"], today)
        if due > horizon:
            return None
        key = (card["id"], due)
        if key not in forecasts:
            forecasts[key] = BillForecast(card["id"], due, closing)
        return forecasts[key]

    by_card = defaultdict(list)
    for f in future_installments(conn, today=today):
        by_card[f.account_id].append(f)
    for card in cards:
        for f in by_card.get(card["id"], []):
            b = bucket(card, f.date)
            if b:
                b.installments_cents += -f.amount_cents
                b.installments += 1
        for r in conn.execute(
            "SELECT date, amount_cents, transfer_id, recurrence_id FROM transactions "
            "WHERE account_id = ? AND status = 'pending'",
            (card["id"],),
        ):
            if r["amount_cents"] > 0 and _pays_closed_bill(conn, card["id"], r):
                continue  # pagamento da fatura já fechada, ainda pendente: não é crédito
            b = bucket(card, date.fromisoformat(r["date"]))
            if b:
                b.pending_cents += -r["amount_cents"]
                b.pending += 1
                if r["recurrence_id"]:
                    b.recurring_cents += -r["amount_cents"]
        if not card["closing_day"] or not card["due_day"]:
            continue
        # Efetivadas no período da fatura aberta. Pela Pluggy o Nubank deixa tudo pendente até
        # fechar, mas lançamentos manuais e OFX entram efetivados. Pagamentos de fatura
        # (entradas com transferência) são da fatura anterior; se o banco já informou esta
        # fatura (card_bills), ela vale e não somamos de novo.
        open_closing, _ = bill_dates(card["closing_day"], card["due_day"], today)
        period_start = add_months(open_closing, -1)
        reported = {
            r[0]
            for r in conn.execute(
                "SELECT due_date FROM card_bills WHERE account_id = ?", (card["id"],)
            )
        }
        for r in conn.execute(
            "SELECT date, amount_cents, recurrence_id FROM transactions WHERE account_id = ? "
            "AND status = 'posted' AND date >= ? "
            "AND NOT (amount_cents > 0 AND transfer_id IS NOT NULL)",
            (card["id"], period_start.isoformat()),
        ):
            b = bucket(card, date.fromisoformat(r["date"]))
            if b and b.due_date.isoformat() not in reported:
                b.posted_cents += -r["amount_cents"]
                b.posted += 1
                if r["recurrence_id"]:
                    b.recurring_cents += -r["amount_cents"]
    return sorted(forecasts.values(), key=lambda b: (b.due_date, b.account_id))


def _pays_closed_bill(conn: sqlite3.Connection, card_id: int, tx: sqlite3.Row) -> bool:
    """Um pagamento pendente pertence a uma fatura já fechada se caiu entre o fechamento e
    alguns dias após o vencimento de uma fatura que o banco já dá como paga, ou se tem o
    valor exato de uma fatura fechada nesse intervalo."""
    if not tx["transfer_id"]:
        return False
    return (
        conn.execute(
            """SELECT 1 FROM card_bills WHERE account_id = ?
               AND ? BETWEEN closing_date AND date(due_date, '+5 days')
               AND (paid_cents >= total_cents OR total_cents = ?)""",
            (card_id, tx["date"], tx["amount_cents"]),
        ).fetchone()
        is not None
    )
