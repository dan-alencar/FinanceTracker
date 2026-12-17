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

from . import installments, ledger, planned, recurrences
from .dates import add_months

LIQUID_KINDS = ("checking", "savings", "cash")


@dataclass(frozen=True)
class Event:
    date: date
    amount_cents: int
    description: str
    kind: str  # recorrencia | fatura | atrasada
    estimated_cents: int = 0  # parte estimada (gastos variáveis) já incluída no valor


@dataclass
class Projection:
    start: date
    days: int
    opening_cents: int
    events: list[Event] = field(default_factory=list)
    balances: list[tuple[date, int]] = field(default_factory=list)
    variable_daily_cents: int = 0  # gasto variável estimado por dia nas contas líquidas
    card_variable_monthly: dict[int, int] = field(default_factory=dict)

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


VARIABLE_MONTHS = 3
DAYS_PER_MONTH = 30.44


def variable_monthly(
    conn: sqlite3.Connection, account_id: int, *, today: date, months: int = VARIABLE_MONTHS
) -> int:
    """Gasto variável típico por mês numa conta: mediana dos últimos meses completos.

    Variável = despesas (e saídas sem categoria) que não são recorrência cadastrada,
    parcela, nem transferência. Estornos na mesma categoria abatem. A mediana ignora um
    mês atípico (uma viagem, uma compra grande)."""
    first = add_months(today.replace(day=1), -months)
    end = today.replace(day=1)
    rows = dict(
        conn.execute(
            """SELECT substr(t.date, 1, 7) AS month, SUM(-t.amount_cents)
               FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
               WHERE t.account_id = ? AND t.date >= ? AND t.date < ?
                 AND t.status IN ('posted', 'pending')
                 AND t.transfer_id IS NULL AND t.recurrence_id IS NULL
                 AND COALESCE(t.installment_total, 1) <= 1
                 AND (c.kind = 'expense' OR (t.category_id IS NULL AND t.amount_cents < 0))
               GROUP BY month""",
            (account_id, first.isoformat(), end.isoformat()),
        ).fetchall()
    )
    totals = sorted(
        max(0, rows.get(add_months(first, k).strftime("%Y-%m"), 0)) for k in range(months)
    )
    if not any(totals):
        return 0
    mid = len(totals) // 2
    return totals[mid] if len(totals) % 2 else (totals[mid - 1] + totals[mid]) // 2


def card_bills(
    conn: sqlite3.Connection,
    card: ledger.Account,
    *,
    today: date,
    horizon: date,
    balance_cents: int,
    recurring: dict[date, int] | None = None,
    variable_daily_cents: int = 0,
) -> dict[date, tuple[int, int]]:
    """Faturas a pagar por vencimento: {vencimento: (valor, parte estimada)}.

    Valor = fechadas não pagas + previstas (pendentes, parcelas, recorrências no cartão)
    + gastos variáveis estimados para os dias ainda abertos de cada fatura. Crédito de
    pagamento adiantado abate a fatura seguinte."""
    due_amounts: dict[date, int] = defaultdict(int)
    estimated: dict[date, int] = defaultdict(int)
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
    posted: dict[date, int] = defaultdict(int)
    for f in installments.bill_forecasts(conn, today=today):
        if f.account_id == card.id:
            has_bank_data = has_bank_data or f.pending > 0
            due_amounts[f.due_date] += f.total_cents - f.posted_cents
            posted[f.due_date] += f.posted_cents
    for due, cents in (recurring or {}).items():
        due_amounts[due] += cents
    if not has_bank_data and balance_cents < 0 and card.due_day:
        due = add_months(today.replace(day=1), 0, day=card.due_day)
        if due < today:
            due = add_months(today.replace(day=1), 1, day=card.due_day)
        due_amounts[due] += -balance_cents  # o saldo já inclui as efetivadas
    else:
        for due, cents in posted.items():
            due_amounts[due] += cents
    if variable_daily_cents and card.closing_day and card.due_day:
        d = today + timedelta(days=1)  # hoje já está nas compras reais (como nas contas)
        while d <= horizon:
            _, due = installments.bill_dates(card.closing_day, card.due_day, d)
            if due <= horizon:
                estimated[due] += variable_daily_cents
            d += timedelta(days=1)
    out: dict[date, tuple[int, int]] = {}
    credit = 0
    for due in sorted(set(due_amounts) | set(estimated)):
        cents = due_amounts[due] + estimated[due] - credit
        credit = max(0, -cents)
        if today <= due <= horizon and cents > 0:
            out[due] = (cents, min(estimated[due], cents))
    return out


def _default_account(conn: sqlite3.Connection) -> int | None:
    v = ledger.get_setting(conn, ledger.DEFAULT_ACCOUNT_KEY)
    return int(v) if v else None


def project(
    conn: sqlite3.Connection,
    *,
    days: int = 90,
    today: date | None = None,
    include_variable: bool | None = None,
) -> Projection:
    """`include_variable`: estima gastos do dia a dia (padrão: config projecao.variaveis)."""
    from . import config

    today = today or date.today()
    if include_variable is None:
        include_variable = bool(config.get("projecao.variaveis"))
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

    # planejados pendentes (atrasados caem hoje; no cartão, vão para a fatura)
    for p in planned.list_all(conn):
        acc = accounts.get(p.account_id) if p.account_id else None
        if acc is not None and acc.kind not in LIQUID_KINDS and acc.kind != "credit_card":
            continue
        when = max(p.due_date, today)
        if acc is not None and acc.kind == "credit_card":
            if acc.closing_day and acc.due_day:
                _, due = installments.bill_dates(acc.closing_day, acc.due_day, when)
                card_extra[(acc.id, due)] += -p.amount_cents
            continue
        if when <= horizon:
            label = p.description
            if p.due_date < today:
                label += f" (previsto para {p.due_date.strftime('%d/%m')})"
            events.append(Event(when, p.amount_cents, label, "planejado"))

    # gastos variáveis (estimados pela mediana mensal recente)
    card_variable: dict[int, int] = {}
    variable_daily = 0
    if include_variable:
        for aid in liquid:
            variable_daily += round(variable_monthly(conn, aid, today=today) / DAYS_PER_MONTH)
        for a in accounts.values():
            if a.kind == "credit_card":
                card_variable[a.id] = variable_monthly(conn, a.id, today=today)

    # faturas
    for card in (a for a in accounts.values() if a.kind == "credit_card"):
        payer = _payer_account(conn, card.id) or default
        if payer not in liquid:
            continue
        recurring = {due: c for (cid, due), c in card_extra.items() if cid == card.id}
        bills = card_bills(
            conn,
            card,
            today=today,
            horizon=horizon,
            balance_cents=balances.get(card.id, 0),
            recurring=recurring,
            variable_daily_cents=round(card_variable.get(card.id, 0) / DAYS_PER_MONTH),
        )
        for due, (cents, est) in bills.items():
            events.append(Event(due, -cents, f"Fatura {card.name}", "fatura", est))

    events.sort(key=lambda e: (e.date, e.amount_cents))
    by_day: dict[date, int] = defaultdict(int)
    for e in events:
        by_day[e.date] += e.amount_cents
    running = opening
    series = []
    for k in range(days + 1):
        d = today + timedelta(days=k)
        running += by_day.get(d, 0) - (variable_daily if k > 0 else 0)
        series.append((d, running))
    return Projection(today, days, opening, events, series, variable_daily, card_variable)


@dataclass
class BillOutlook:
    """A fatura aberta de um cartão e o efeito do pagamento no saldo disponível."""

    card: ledger.Account
    closing: date
    due: date
    current_cents: int  # já na fatura: pendentes, parcelas, recorrências no cartão
    estimated_cents: int  # gastos variáveis previstos até o fechamento
    opening_cents: int  # disponível hoje
    incomes_cents: int  # entradas previstas até o vencimento
    fixed_cents: int  # gastos fixos (recorrências) até o vencimento, inclusive atrasados
    other_bills_cents: int  # outras faturas que vencem antes (ou no mesmo dia)
    variable_cents: int  # gasto variável estimado nas contas até o vencimento
    after_cents: int  # saldo no vencimento, depois de pagar
    closed_unpaid: list[tuple[date, int]] = field(default_factory=list)

    @property
    def total_cents(self) -> int:
        return self.current_cents + self.estimated_cents

    @property
    def before_cents(self) -> int:
        return self.after_cents + self.total_cents


def bill_outlook(
    conn: sqlite3.Connection,
    card: ledger.Account,
    *,
    today: date | None = None,
    include_variable: bool | None = None,
) -> BillOutlook | None:
    """Fatura aberta (a que recebe as compras de hoje) e como fica o saldo ao pagá-la."""
    today = today or date.today()
    if not card.closing_day or not card.due_day:
        return None
    closing, due = installments.bill_dates(card.closing_day, card.due_day, today)
    p = project(conn, days=(due - today).days, today=today, include_variable=include_variable)
    name = f"Fatura {card.name}"
    this_bill = next(
        (e for e in p.events if e.kind == "fatura" and e.date == due and e.description == name),
        None,
    )
    total = -this_bill.amount_cents if this_bill else 0
    est = this_bill.estimated_cents if this_bill else 0
    closed = [
        (date.fromisoformat(r["due_date"]), r["total_cents"] - r["paid_cents"])
        for r in conn.execute(
            "SELECT due_date, total_cents, paid_cents FROM card_bills WHERE account_id = ? "
            "AND due_date >= ? AND due_date < ? AND paid_cents < total_cents",
            (card.id, today.isoformat(), due.isoformat()),
        )
    ]
    others = [e for e in p.events if e.kind == "fatura" and e is not this_bill]
    return BillOutlook(
        card=card,
        closing=closing,
        due=due,
        current_cents=total - est,
        estimated_cents=est,
        opening_cents=p.opening_cents,
        incomes_cents=sum(e.amount_cents for e in p.events if e.amount_cents > 0),
        fixed_cents=-sum(
            e.amount_cents
            for e in p.events
            if e.kind in ("recorrencia", "atrasada") and e.amount_cents < 0
        ),
        other_bills_cents=-sum(e.amount_cents for e in others),
        variable_cents=p.variable_daily_cents * (due - today).days,
        after_cents=dict(p.balances)[due],
        closed_unpaid=closed,
    )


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


@dataclass(frozen=True)
class CardOverview:
    """Faturas de um cartão separadas em: fechada a pagar, atual (aberta) e próximas."""

    closed_cents: int  # faturas já fechadas e ainda não pagas
    closed_due: date | None
    current_cents: int  # fatura aberta: recebe as compras de hoje
    current_due: date | None
    future_cents: int  # faturas seguintes: parcelas e recorrências já assumidas


def card_overview(
    conn: sqlite3.Connection, card: ledger.Account, *, today: date | None = None
) -> CardOverview:
    """Só valores certos (sem estimar gastos variáveis)."""
    today = today or date.today()
    p = project(conn, days=400, today=today, include_variable=False)
    name = f"Fatura {card.name}"
    bills = [e for e in p.events if e.kind == "fatura" and e.description == name]
    if card.closing_day and card.due_day:
        _, due = installments.bill_dates(card.closing_day, card.due_day, today)
    else:  # sem dados de fechamento: a próxima a vencer faz o papel da atual
        due = bills[0].date if bills else None
    closed = [e for e in bills if due and e.date < due]
    current = [e for e in bills if e.date == due]
    future = [e for e in bills if due and e.date > due]
    return CardOverview(
        closed_cents=-sum(e.amount_cents for e in closed),
        closed_due=closed[0].date if closed else None,
        current_cents=-sum(e.amount_cents for e in current),
        current_due=due,
        future_cents=-sum(e.amount_cents for e in future),
    )
