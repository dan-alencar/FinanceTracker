"""Limite de gasto por ciclo da fatura.

O ciclo vai de um fechamento do cartão principal ao seguinte (compra no dia do fechamento já
é do ciclo novo). O limite compara com o valor definido em `ft orcamento limite`:

- a fatura atual inteira: compras, parcelas e os recorrentes do cartão (o que ainda não foi
  cobrado entra pelo valor cadastrado);
- os recorrentes pagos por transferência que ainda faltam pagar no ciclo. Os já pagos saem.

Movimentações avulsas da conta (Pix, entradas e saídas) ficam fora. Os gastos esporádicos do
cartão (alimentação, lazer...) ganham uma previsão por categoria até o fechamento, só como
referência: não entram na barra.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import budget, installments, ledger, recurrences
from .budget import month_bounds
from .dates import add_months

HISTORY_CYCLES = 3


@dataclass(frozen=True)
class RecurringItem:
    description: str
    cents: int  # valor no ciclo (positivo): o pago, se já pago; senão o cadastrado
    on_card: bool
    paid: bool = False
    rec_id: int = 0
    manual: bool = False  # status definido à mão neste ciclo


@dataclass(frozen=True)
class CategoryForecast:
    name: str
    spent_cents: int  # já gasto no ciclo
    typical_cents: int  # ciclo típico (mediana dos anteriores)
    remaining_cents: int  # previsto até o fechamento


@dataclass(frozen=True)
class CycleLimit:
    start: date
    end: date  # exclusivo: o próximo fechamento
    limit_cents: int
    bill_cents: int  # fatura atual sem recorrentes (compras avulsas + parcelas)
    recurring: list[RecurringItem] = field(default_factory=list)
    forecast: list[CategoryForecast] = field(default_factory=list)
    card_name: str | None = None
    sporadic_out_cents: int = 0  # Pix/débitos avulsos da conta no ciclo (fora do limite)
    sporadic_in_cents: int = 0  # entradas avulsas da conta no ciclo (fora do limite)

    @property
    def last_day(self) -> date:
        return self.end - timedelta(days=1)

    @property
    def recurring_card_cents(self) -> int:
        return sum(r.cents for r in self.recurring if r.on_card)

    @property
    def recurring_direct_cents(self) -> int:
        return sum(r.cents for r in self.recurring if not r.on_card)

    @property
    def recurring_cents(self) -> int:
        return sum(r.cents for r in self.recurring)

    @property
    def recurring_open_cents(self) -> int:
        return sum(r.cents for r in self.recurring if not r.paid)

    @property
    def card_bill_cents(self) -> int:
        """Fatura atual inteira: compras + recorrentes do cartão (cobrados ou a cobrar)."""
        return self.bill_cents + self.recurring_card_cents

    @property
    def direct_open_cents(self) -> int:
        """Recorrentes por transferência ainda não pagos no ciclo."""
        return sum(r.cents for r in self.recurring if not r.on_card and not r.paid)

    @property
    def direct_paid_cents(self) -> int:
        return sum(r.cents for r in self.recurring if not r.on_card and r.paid)

    @property
    def spent_cents(self) -> int:
        """O que a barra mede: fatura atual + recorrentes por transferência ainda a pagar.
        Os já pagos por Pix saem do limite, como os demais Pix."""
        return self.card_bill_cents + self.direct_open_cents

    @property
    def used_pct(self) -> float:
        return 100 * self.spent_cents / self.limit_cents if self.limit_cents else 0.0

    @property
    def remaining_cents(self) -> int:
        return self.limit_cents - self.spent_cents

    @property
    def forecast_cents(self) -> int:
        return sum(f.remaining_cents for f in self.forecast)

    @property
    def projected_cents(self) -> int:
        """Referência: onde o ciclo deve fechar se os esporádicos seguirem o histórico."""
        return self.spent_cents + self.forecast_cents

    @property
    def projected_pct(self) -> float:
        return 100 * self.projected_cents / self.limit_cents if self.limit_cents else 0.0


def cycle(conn: sqlite3.Connection, today: date) -> tuple[date, date, str | None]:
    """Ciclo da fatura aberta do cartão principal; sem cartão com fechamento, o mês."""
    card = conn.execute(
        "SELECT name, closing_day, due_day FROM accounts WHERE kind = 'credit_card' "
        "AND archived = 0 AND closing_day IS NOT NULL AND due_day IS NOT NULL ORDER BY id LIMIT 1"
    ).fetchone()
    if card is None:
        start, end = month_bounds(today.strftime("%Y-%m"))
        return start, end, None
    closing, _ = installments.bill_dates(card["closing_day"], card["due_day"], today)
    return add_months(closing, -1, day=card["closing_day"]), closing, card["name"]


def _bill_without_recurring(conn: sqlite3.Connection, today: date) -> int:
    """Soma das faturas abertas (todos os cartões) menos o que está ligado a recorrências."""
    cards = {
        r["id"]: r
        for r in conn.execute(
            "SELECT id, closing_day, due_day FROM accounts WHERE kind = 'credit_card' "
            "AND archived = 0 AND closing_day IS NOT NULL AND due_day IS NOT NULL"
        )
    }
    total = 0
    for f in installments.bill_forecasts(conn, today=today, months=2):
        card = cards.get(f.account_id)
        if card is None:
            continue
        _, open_due = installments.bill_dates(card["closing_day"], card["due_day"], today)
        if f.due_date == open_due:
            total += f.total_cents - f.recurring_cents
    return max(0, total)


def _overrides_key(start: date) -> str:
    return f"recorrencias_ciclo_{start.isoformat()}"


def overrides(conn: sqlite3.Connection, start: date) -> dict[int, bool]:
    raw = ledger.get_setting(conn, _overrides_key(start))
    return {int(k): v for k, v in json.loads(raw).items()} if raw else {}


def mark(
    conn: sqlite3.Connection, rec_ids: list[int], paid: bool | None, *, today: date | None = None
) -> tuple[date, date]:
    """Corrige à mão o status (pago/a pagar) de recorrentes no ciclo atual; None volta ao
    automático. Vale só para este ciclo."""
    start, end, _ = cycle(conn, today or date.today())
    for rec_id in rec_ids:
        recurrences.get(conn, rec_id)  # valida
    current = overrides(conn, start)
    for rec_id in rec_ids:
        if paid is None:
            current.pop(rec_id, None)
        else:
            current[rec_id] = paid
    ledger.set_setting(
        conn, _overrides_key(start), json.dumps({str(k): v for k, v in current.items()})
    )
    return start, end


def _payment(
    conn: sqlite3.Connection, rec: recurrences.Recurrence, start: date, end: date
) -> int | None:
    """Valor pago no ciclo: cobranças ligadas à recorrência dentro do ciclo ou, para quem
    paga adiantado, até alguns dias antes da ocorrência que cai no ciclo (ex.: 30/11 para o
    dia 3). Uma cobrança do mês anterior longe da data (Tim em 26/11) não conta."""
    window = timedelta(days=recurrences.MATCH_WINDOW_DAYS[rec.frequency])
    occ = recurrences.occurrences(rec, start, end - timedelta(days=1))
    first = min([start, *(d - window for d in occ)])
    r = conn.execute(
        "SELECT SUM(-amount_cents), COUNT(*) FROM transactions WHERE recurrence_id = ? "
        "AND status IN ('posted', 'pending') AND date >= ? AND date < ?",
        (rec.id, first.isoformat(), end.isoformat()),
    ).fetchone()
    return r[0] if r[1] else None


def _recurring_items(conn: sqlite3.Connection, start: date, end: date) -> list[RecurringItem]:
    kinds = {r[0]: r[1] for r in conn.execute("SELECT id, kind FROM accounts")}
    manual = overrides(conn, start)
    items = []
    for rec in recurrences.list_all(conn):
        if rec.amount_cents >= 0:
            continue
        if rec.start_date >= end or (rec.end_date and rec.end_date < start):
            continue
        if rec.frequency == "monthly" and rec.interval == 1:
            times = 1  # cíclica: uma vez por fatura, qualquer que seja o dia
        else:
            times = len(recurrences.occurrences(rec, start, end - timedelta(days=1)))
        if times:
            on_card = kinds.get(rec.account_id) == "credit_card"
            expected = -rec.amount_cents * times
            paid_cents = _payment(conn, rec, start, end)
            paid = manual.get(rec.id, paid_cents is not None)
            # pago: vale o que saiu (se houver cobrança ligada); a pagar: o valor cadastrado
            cents = paid_cents if paid and paid_cents else expected
            items.append(
                RecurringItem(
                    rec.description, cents, on_card, paid, rec.id, manual=rec.id in manual
                )
            )
    items.sort(key=lambda r: -r.cents)
    return items


def _sporadic_card_spend(
    conn: sqlite3.Connection, start: date, end: date
) -> list[tuple[str, int, int]]:
    """(categoria, dia do ciclo, valor) das compras avulsas no cartão: sem recorrências,
    parcelas ou transferências; estornos entram negativos."""
    rows = conn.execute(
        """SELECT COALESCE(c.name, 'Sem categoria'), t.date, -t.amount_cents
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           LEFT JOIN categories c ON c.id = t.category_id
           WHERE a.kind = 'credit_card' AND t.date >= ? AND t.date < ?
             AND t.status IN ('posted', 'pending')
             AND t.transfer_id IS NULL AND t.recurrence_id IS NULL
             AND COALESCE(t.installment_total, 1) <= 1
             AND COALESCE(c.kind, CASE WHEN t.amount_cents > 0 THEN 'income' ELSE 'expense' END)
                 = 'expense'""",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return [(r[0], (date.fromisoformat(r[1]) - start).days, r[2]) for r in rows]


def forecast(
    conn: sqlite3.Connection,
    start: date,
    end: date,
    today: date,
    *,
    cycles: int = HISTORY_CYCLES,
    closing_day: int | None = None,
) -> list[CategoryForecast]:
    """Previsão dos gastos esporádicos do cartão até o fim do ciclo, por categoria.

    Para cada categoria: ciclo típico = mediana do total nos últimos ciclos; fração que ainda
    falta = quanto, nesses ciclos, foi gasto do dia de hoje em diante (o ritmo real do seu
    ciclo, não uma reta: quem faz mercado logo depois do salário gasta mais no começo).
    Sem histórico do ritmo, usa os dias que faltam."""
    day = (today - start).days + 1  # amanhã em diante (as compras de hoje já estão lançadas)
    cycle_days = (end - start).days
    linear = max(0.0, (cycle_days - day) / cycle_days) if cycle_days else 0.0
    totals: dict[str, list[int]] = defaultdict(list)
    after: dict[str, int] = defaultdict(int)
    for k in range(1, cycles + 1):
        s = add_months(start, -k, day=closing_day) if closing_day else add_months(start, -k)
        e = add_months(start, -k + 1, day=closing_day) if closing_day else add_months(start, -k + 1)
        per_cat: dict[str, int] = defaultdict(int)
        for name, offset, cents in _sporadic_card_spend(conn, s, e):
            per_cat[name] += cents
            if offset >= day:
                after[name] += cents
        for name in set(per_cat) | set(totals):
            totals[name].append(max(0, per_cat.get(name, 0)))
    for name in totals:  # categoria que apareceu depois: ciclos anteriores contam zero
        totals[name] = [0] * (cycles - len(totals[name])) + totals[name]
    spent: dict[str, int] = defaultdict(int)
    for name, _, cents in _sporadic_card_spend(conn, start, today + timedelta(days=1)):
        spent[name] += cents
    out = []
    for name in set(totals) | set(spent):
        history = totals.get(name, [0] * cycles)
        typical = int(statistics.median(history))
        hist_sum = sum(history)
        share = max(0.0, after[name] / hist_sum) if hist_sum > 0 else linear
        remaining = round(typical * min(1.0, share))
        if typical or spent[name]:
            out.append(CategoryForecast(name, max(0, spent[name]), typical, remaining))
    out.sort(key=lambda f: (-f.remaining_cents, -f.spent_cents))
    return out


def account_sporadic(conn: sqlite3.Connection, start: date, end: date) -> tuple[int, int]:
    """(saídas, entradas) avulsas das contas no ciclo: sem transferências entre contas
    próprias e sem recorrentes. Informativo: não entra no limite."""
    r = conn.execute(
        """SELECT COALESCE(SUM(CASE WHEN t.amount_cents < 0 THEN -t.amount_cents END), 0),
                  COALESCE(SUM(CASE WHEN t.amount_cents > 0 THEN t.amount_cents END), 0)
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE a.kind IN ('checking', 'savings', 'cash')
             AND t.date >= ? AND t.date < ? AND t.status IN ('posted', 'pending')
             AND t.transfer_id IS NULL AND t.recurrence_id IS NULL""",
        (start.isoformat(), end.isoformat()),
    ).fetchone()
    return r[0], r[1]


def compute(conn: sqlite3.Connection, today: date | None = None) -> CycleLimit | None:
    limit = budget.get_limit(conn)
    if limit is None:
        return None
    today = today or date.today()
    start, end, card = cycle(conn, today)
    closing = conn.execute(
        "SELECT closing_day FROM accounts WHERE kind = 'credit_card' AND archived = 0 "
        "AND closing_day IS NOT NULL AND due_day IS NOT NULL ORDER BY id LIMIT 1"
    ).fetchone()
    out, inflow = account_sporadic(conn, start, end)
    return CycleLimit(
        sporadic_out_cents=out,
        sporadic_in_cents=inflow,
        start=start,
        end=end,
        limit_cents=limit,
        bill_cents=_bill_without_recurring(conn, today),
        recurring=_recurring_items(conn, start, end),
        forecast=forecast(conn, start, end, today, closing_day=closing[0] if closing else None),
        card_name=card,
    )
