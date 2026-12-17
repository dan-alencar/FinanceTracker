"""Resumo do mês e orçamento por categoria.

Gasto = saídas em categorias de despesa (e sem categoria), efetivadas ou pendentes, menos
estornos/reembolsos na mesma categoria. Transferências (tipo `transfer` ou vinculadas por
`transfer_id`) nunca contam: pagar a fatura não é gastar, as compras é que são.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import installments, ledger
from .dates import add_months


class BudgetError(ledger.LedgerError):
    pass


@dataclass
class CategoryLine:
    category_id: int | None
    name: str
    kind: str
    total_cents: int  # despesas positivas = gasto; receitas positivas = entrada
    count: int
    budget_cents: int | None = None

    @property
    def used_pct(self) -> float | None:
        if not self.budget_cents:
            return None
        return 100 * self.total_cents / self.budget_cents


@dataclass
class MonthSummary:
    month: str  # AAAA-MM
    income_cents: int = 0
    expense_cents: int = 0
    transfers_cents: int = 0  # movido entre contas próprias (não é gasto nem receita)
    lines: list[CategoryLine] = field(default_factory=list)

    @property
    def net_cents(self) -> int:
        return self.income_cents - self.expense_cents

    @property
    def over_budget(self) -> list[CategoryLine]:
        return [ln for ln in self.lines if ln.budget_cents and ln.total_cents > ln.budget_cents]


def month_bounds(month: str) -> tuple[date, date]:
    start = date.fromisoformat(month + "-01")
    end = add_months(start, 1)
    return start, end


def parse_month(text: str | None, *, today: date | None = None) -> str:
    """'2026-12', '12/2026', '12' (ano corrente), 'passado'/'anterior' ou None (mês atual)."""
    today = today or date.today()
    if not text:
        return today.strftime("%Y-%m")
    t = text.strip().lower()
    if t in ("passado", "anterior"):
        return add_months(today.replace(day=1), -1).strftime("%Y-%m")
    try:
        if "-" in t:
            y, m = t.split("-")
        elif "/" in t:
            m, y = t.split("/")
            y = y if len(y) == 4 else f"20{y}"
        else:
            y, m = str(today.year), t
        d = date(int(y), int(m), 1)
    except ValueError:
        raise BudgetError(
            f"mês inválido: {text!r} (use 12/2026, 2026-12, 12 ou 'passado')"
        ) from None
    return d.strftime("%Y-%m")


def budgets_for(conn: sqlite3.Connection, month: str) -> dict[int, int]:
    """Limite por categoria no mês: o específico do mês vence o padrão ('*')."""
    out: dict[int, int] = {}
    for r in conn.execute(
        "SELECT category_id, month, limit_cents FROM budgets WHERE month IN ('*', ?) "
        "ORDER BY month = '*' DESC",
        (month,),
    ):
        out[r["category_id"]] = r["limit_cents"]
    return out


def set_budget(
    conn: sqlite3.Connection, category: ledger.Category, limit_cents: int, month: str | None = None
) -> None:
    if category.kind != "expense":
        raise BudgetError("orçamento só vale para categorias de despesa")
    if limit_cents <= 0:
        raise BudgetError("o limite deve ser positivo")
    conn.execute(
        "INSERT INTO budgets (category_id, month, limit_cents) VALUES (?, ?, ?) "
        "ON CONFLICT (category_id, month) DO UPDATE SET limit_cents = excluded.limit_cents",
        (category.id, month or "*", limit_cents),
    )


def remove_budget(conn: sqlite3.Connection, category: ledger.Category, month: str | None = None):
    n = conn.execute(
        "DELETE FROM budgets WHERE category_id = ? AND month = ?", (category.id, month or "*")
    ).rowcount
    if not n:
        raise BudgetError(f"não há orçamento para {category.name}")


def summary(conn: sqlite3.Connection, month: str) -> MonthSummary:
    start, end = month_bounds(month)
    s = summary_range(conn, start, end, month=month)
    limits = budgets_for(conn, month)
    lines = {(ln.category_id, ln.kind): ln for ln in s.lines}
    for cat_id, limit in limits.items():
        key = (cat_id, "expense")
        if key not in lines:
            name = conn.execute("SELECT name FROM categories WHERE id = ?", (cat_id,)).fetchone()
            lines[key] = CategoryLine(cat_id, name["name"] if name else "?", "expense", 0, 0)
        lines[key].budget_cents = limit
    s.lines = sorted(lines.values(), key=lambda ln: (ln.kind != "income", -ln.total_cents))
    return s


def summary_range(
    conn: sqlite3.Connection, start: date, end: date, *, month: str = ""
) -> MonthSummary:
    """Receitas e despesas por categoria em [start, end), sem transferências."""
    rows = conn.execute(
        """SELECT t.category_id, COALESCE(c.name, 'Sem categoria') AS name,
                  COALESCE(c.kind, CASE WHEN t.amount_cents > 0 THEN 'income' ELSE 'expense' END)
                      AS kind,
                  t.transfer_id IS NOT NULL AS linked,
                  SUM(t.amount_cents) AS total, COUNT(*) AS n,
                  SUM(CASE WHEN t.amount_cents > 0 THEN t.amount_cents ELSE 0 END) AS inflow
           FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.date >= ? AND t.date < ? AND t.status IN ('posted', 'pending')
           GROUP BY 1, 2, 3, 4""",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    s = MonthSummary(month=month)
    lines: dict[tuple, CategoryLine] = {}
    for r in rows:
        if r["kind"] == "transfer" or r["linked"]:
            s.transfers_cents += r["inflow"]  # valor movimentado (a ponta de entrada)
            continue
        key = (r["category_id"], r["kind"])
        line = lines.setdefault(key, CategoryLine(r["category_id"], r["name"], r["kind"], 0, 0))
        # despesa: gasto positivo (estornos abatem); receita: entrada positiva
        line.total_cents += -r["total"] if r["kind"] == "expense" else r["total"]
        line.count += r["n"]
    s.lines = sorted(lines.values(), key=lambda ln: (ln.kind != "income", -ln.total_cents))
    s.income_cents = sum(ln.total_cents for ln in s.lines if ln.kind == "income")
    s.expense_cents = sum(ln.total_cents for ln in s.lines if ln.kind == "expense")
    return s


def history(
    conn: sqlite3.Connection, months: int = 6, *, today: date | None = None
) -> list[MonthSummary]:
    today = today or date.today()
    first = add_months(today.replace(day=1), -(months - 1))
    return [summary(conn, add_months(first, k).strftime("%Y-%m")) for k in range(months)]


# --------------------------------------------------------------------------- limite mensal total

LIMIT_KEY = "limite_mensal"


@dataclass(frozen=True)
class MonthlyLimit:
    start: date  # início do ciclo (dia do fechamento da fatura, ou dia 1)
    end: date  # fim do ciclo, exclusivo (próximo fechamento, ou dia 1 do mês seguinte)
    limit_cents: int
    card_cents: int  # fatura atual (aberta), com as recorrências cobradas no cartão
    recurring_paid_cents: int  # recorrências do ciclo pagas fora do cartão
    recurring_reserved_cents: int  # recorrências que ainda vencem no ciclo (já reservadas)
    card_name: str | None = None  # cartão cujo fechamento define o ciclo

    @property
    def spent_cents(self) -> int:
        return self.card_cents + self.recurring_paid_cents + self.recurring_reserved_cents

    @property
    def last_day(self) -> date:
        return self.end - timedelta(days=1)

    @property
    def used_pct(self) -> float:
        return 100 * self.spent_cents / self.limit_cents if self.limit_cents else 0.0

    @property
    def remaining_cents(self) -> int:
        return self.limit_cents - self.spent_cents


def get_limit(conn: sqlite3.Connection) -> int | None:
    raw = ledger.get_setting(conn, LIMIT_KEY)
    return int(raw) if raw else None


def set_limit(conn: sqlite3.Connection, cents: int | None) -> None:
    """Limite de gasto total por mês (todas as categorias); None remove."""
    if cents is not None and cents <= 0:
        raise BudgetError("o limite precisa ser maior que zero")
    ledger.set_setting(conn, LIMIT_KEY, str(cents) if cents else "")


def limit_cycle(conn: sqlite3.Connection, today: date) -> tuple[date, date, str | None]:
    """Ciclo do limite: o da fatura aberta do cartão principal (fechamento a fechamento).
    Sem cartão com dia de fechamento, cai no mês do calendário."""
    card = conn.execute(
        "SELECT name, closing_day, due_day FROM accounts WHERE kind = 'credit_card' "
        "AND archived = 0 AND closing_day IS NOT NULL AND due_day IS NOT NULL ORDER BY id LIMIT 1"
    ).fetchone()
    if card is None:
        start, end = month_bounds(today.strftime("%Y-%m"))
        return start, end, None
    closing, _ = installments.bill_dates(card["closing_day"], card["due_day"], today)
    return add_months(closing, -1, day=card["closing_day"]), closing, card["name"]


def monthly_limit(conn: sqlite3.Connection, today: date | None = None) -> MonthlyLimit | None:
    """Limite do ciclo da fatura: fatura atual do cartão + recorrências pagas fora dele.

    A parte do cartão é exatamente a fatura aberta (o mesmo valor do painel e de `ft fatura`),
    incluindo as recorrências cobradas no cartão. As demais recorrências de gasto que vencem
    no ciclo contam pelo valor pago (pagamento até alguns dias antes vale) ou, se ainda não
    foram pagas, pelo valor previsto (reservado). Pix avulsos e débitos não entram."""
    from . import projection, recurrences

    limit = get_limit(conn)
    if limit is None:
        return None
    today = today or date.today()
    start, end, card = limit_cycle(conn, today)
    kinds = {r[0]: r[1] for r in conn.execute("SELECT id, kind FROM accounts")}
    card_cents = sum(
        projection.card_overview(conn, a, today=today).current_cents
        for a in ledger.list_accounts(conn)
        if a.kind == "credit_card"
    )
    paid = reserved = 0
    for rec in recurrences.list_all(conn):
        if rec.amount_cents >= 0 or kinds.get(rec.account_id) == "credit_card":
            continue
        window = timedelta(days=recurrences.MATCH_WINDOW_DAYS[rec.frequency])
        txs = [
            (date.fromisoformat(r[0]), r[1], kinds.get(r[2]))
            for r in conn.execute(
                "SELECT date, amount_cents, account_id FROM transactions "
                "WHERE recurrence_id = ? AND status IN ('posted', 'pending')",
                (rec.id,),
            )
        ]
        used: set[int] = set()
        for occ in recurrences.occurrences(rec, start, end - timedelta(days=1)):
            near = [
                k for k, (d, _, _) in enumerate(txs) if k not in used and abs(d - occ) <= window
            ]
            if near:
                k = min(near, key=lambda k: abs(txs[k][0] - occ))
                used.add(k)
                if txs[k][2] != "credit_card":  # pago no cartão já está na fatura
                    paid += -txs[k][1]
            else:
                reserved += -rec.amount_cents
    return MonthlyLimit(start, end, limit, card_cents, paid, reserved, card)
