"""Projeção do saldo disponível dia a dia.

Saldo de hoje das contas líquidas (corrente, poupança, dinheiro)
+ recorrências ainda não pagas (as atrasadas entram hoje)
- faturas dos cartões no vencimento:
    · fechadas e ainda não pagas (`card_bills`: total - pago),
    · previstas (compras pendentes + parcelas futuras + recorrências lançadas no cartão),
    · cartão sem dados do banco: o saldo devedor atual vence na próxima data de vencimento.

Cada fatura sai da conta que costuma pagá-la (a da última transferência de pagamento) ou da
conta padrão. Investimentos não entram: não é dinheiro disponível.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import installments, ledger, recurrences
from .dates import add_months

LIQUID_KINDS = ("checking", "savings", "cash")


@dataclass(frozen=True)
class Event:
    date: date
    amount_cents: int
    description: str
    kind: str  # recorrencia | fatura | atrasada


@dataclass
class Projection:
    start: date
    days: int
    opening_cents: int
    events: list[Event] = field(default_factory=list)
    balances: list[tuple[date, int]] = field(default_factory=list)

    @property
    def lowest(self) -> tuple[date, int]:
        return min(self.balances, key=lambda b: (b[1], b[0]))

    @property
    def first_negative(self) -> date | None:
        return next((d for d, b in self.balances if b < 0), None)

    @property
    def closing_cents(self) -> int:
        return self.balances[-1][1]


def _payer_account(conn: sqlite3.Connection, card_id: int) -> int | None:
    """Conta que pagou a última fatura deste cartão (ponta de saída da transferência)."""
    r = conn.execute(
        """SELECT o.account_id FROM transactions i
           JOIN transactions o ON o.transfer_id = i.transfer_id AND o.id <> i.id
           WHERE i.account_id = ? AND i.amount_cents > 0 AND i.transfer_id IS NOT NULL
           ORDER BY i.date DESC LIMIT 1""",
        (card_id,),
    ).fetchone()
    return r["account_id"] if r else None


def _default_account(conn: sqlite3.Connection) -> int | None:
    v = ledger.get_setting(conn, ledger.DEFAULT_ACCOUNT_KEY)
    return int(v) if v else None


def project(conn: sqlite3.Connection, *, days: int = 90, today: date | None = None) -> Projection:
    today = today or date.today()
    horizon = today + timedelta(days=days)
    accounts = {a.id: a for a in ledger.list_accounts(conn)}
    balances = dict((a.id, b) for a, b in ledger.account_balances(conn, as_of=today))
    liquid = {aid for aid, a in accounts.items() if a.kind in LIQUID_KINDS}
    default = _default_account(conn)
    opening = sum(balances[aid] for aid in liquid)
    events: list[Event] = []

    # recorrências (as do cartão viram parte da fatura)
    card_extra: dict[tuple[int, date], int] = defaultdict(int)
    for rec in recurrences.list_all(conn):
        acc = accounts.get(rec.account_id) if rec.account_id else None
        if acc is not None and acc.kind not in LIQUID_KINDS and acc.kind != "credit_card":
            continue  # aporte automático em investimento etc.: fora do disponível
        st = recurrences.status(conn, rec, today=today)
        window = recurrences.MATCH_WINDOW_DAYS[rec.frequency]
        paid = {
            date.fromisoformat(r["date"])
            for r in conn.execute(
                "SELECT date FROM transactions WHERE recurrence_id = ?", (rec.id,)
            )
        }
        dates = [
            d
            for d in recurrences.occurrences(rec, today, horizon)
            if not any(abs((p - d).days) <= window for p in paid)
        ]
        if acc is not None and acc.kind == "credit_card":
            if acc.closing_day and acc.due_day:
                for d in dates:
                    _, due = installments.bill_dates(acc.closing_day, acc.due_day, d)
                    card_extra[(acc.id, due)] += -rec.amount_cents
            continue
        for d in st.overdue:
            label = f"{rec.description} (atrasada desde {d.strftime('%d/%m')})"
            events.append(Event(today, rec.amount_cents, label, "atrasada"))
        for d in dates:
            events.append(Event(d, rec.amount_cents, rec.description, "recorrencia"))

    # faturas
    for card in (a for a in accounts.values() if a.kind == "credit_card"):
        payer = _payer_account(conn, card.id) or default
        if payer not in liquid:
            continue
        due_amounts: dict[date, int] = defaultdict(int)
        has_bank_data = False
        for b in conn.execute(
            "SELECT due_date, total_cents, paid_cents FROM card_bills "
            "WHERE account_id = ? AND due_date >= ?",
            (card.id, today.isoformat()),
        ):
            has_bank_data = True
            remaining = b["total_cents"] - b["paid_cents"]
            if remaining > 0:
                due_amounts[date.fromisoformat(b["due_date"])] += remaining
        forecasts = [
            f for f in installments.bill_forecasts(conn, today=today) if f.account_id == card.id
        ]
        for f in forecasts:
            has_bank_data = has_bank_data or f.pending > 0
            due_amounts[f.due_date] += f.total_cents
        for (card_id, due), cents in card_extra.items():
            if card_id == card.id:
                due_amounts[due] += cents
        if not has_bank_data and balances.get(card.id, 0) < 0 and card.due_day:
            due = today.replace(day=1)
            due = add_months(due, 0, day=card.due_day)
            if due < today:
                due = add_months(today.replace(day=1), 1, day=card.due_day)
            due_amounts[due] += -balances[card.id]
        credit = 0  # pagamento adiantado maior que a fatura: sobra abate a seguinte
        for due in sorted(due_amounts):
            cents = due_amounts[due] - credit
            credit = max(0, -cents)
            if today <= due <= horizon and cents > 0:
                events.append(Event(due, -cents, f"Fatura {card.name}", "fatura"))

    events.sort(key=lambda e: (e.date, e.amount_cents))
    by_day: dict[date, int] = defaultdict(int)
    for e in events:
        by_day[e.date] += e.amount_cents
    running = opening
    series = []
    for k in range(days + 1):
        d = today + timedelta(days=k)
        running += by_day.get(d, 0)
        series.append((d, running))
    return Projection(today, days, opening, events, series)


SPARK = "▁▂▃▄▅▆▇█"


def sparkline(values: list[int], width: int = 60) -> str:
    if not values:
        return ""
    if len(values) > width:  # reamostra em `width` faixas, pelo mínimo de cada uma
        bounds = [round(k * len(values) / width) for k in range(width + 1)]
        sampled = [min(values[bounds[k] : bounds[k + 1]]) for k in range(width)]
    else:
        sampled = list(values)
    lo, hi = min(sampled), max(sampled)
    if hi == lo:
        return SPARK[3] * len(sampled)
    return "".join(SPARK[int((v - lo) / (hi - lo) * (len(SPARK) - 1))] for v in sampled)
