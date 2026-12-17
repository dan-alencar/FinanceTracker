"""Recorrências: contas fixas, assinaturas, salário.

Uma recorrência descreve o que se espera (valor, dia, frequência). As ocorrências não são
gravadas: são calculadas. A conciliação liga cada lançamento real à recorrência
(`transactions.recurrence_id`), o que permite saber o que já foi pago, o que vence e o que
está atrasado, e alimenta a projeção de fluxo de caixa.
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from . import ledger
from .dates import add_months
from .text import name_key

FREQUENCIES = {"semanal": "weekly", "mensal": "monthly", "anual": "yearly"}
FREQUENCY_LABELS = {"weekly": "semanal", "monthly": "mensal", "yearly": "anual"}
MATCH_WINDOW_DAYS = {"weekly": 2, "monthly": 8, "yearly": 10}
MIN_SUGGEST_MONTHS = 3


class RecurrenceError(ledger.LedgerError):
    pass


@dataclass(frozen=True)
class Recurrence:
    id: int
    description: str
    amount_cents: int
    account_id: int | None
    category_id: int | None
    frequency: str
    interval: int
    day: int
    month: int | None
    start_date: date
    end_date: date | None
    match_pattern: str | None
    tolerance_pct: int
    active: bool

    @property
    def pattern(self) -> str:
        return self.match_pattern or name_key(self.description)

    @property
    def frequency_label(self) -> str:
        base = FREQUENCY_LABELS[self.frequency]
        return base if self.interval == 1 else f"{base} (a cada {self.interval})"


@dataclass
class RecurrenceStatus:
    recurrence: Recurrence
    last_paid: date | None
    last_amount_cents: int | None
    next_due: date | None
    overdue: list[date]


@dataclass
class Suggestion:
    description: str
    pattern: str
    amount_cents: int
    day: int
    months: int
    account_id: int
    category_id: int | None
    start: date

    @property
    def key(self) -> str:
        """Identidade estável do padrão (conta, texto, entrada/saída) para avisos e ignorados."""
        return f"{self.account_id}:{'in' if self.amount_cents > 0 else 'out'}:{self.pattern}"


def _row(r: sqlite3.Row) -> Recurrence:
    return Recurrence(
        id=r["id"],
        description=r["description"],
        amount_cents=r["amount_cents"],
        account_id=r["account_id"],
        category_id=r["category_id"],
        frequency=r["frequency"],
        interval=r["interval"],
        day=r["day"],
        month=r["month"],
        start_date=date.fromisoformat(r["start_date"]),
        end_date=date.fromisoformat(r["end_date"]) if r["end_date"] else None,
        match_pattern=r["match_pattern"],
        tolerance_pct=r["tolerance_pct"],
        active=bool(r["active"]),
    )


# --------------------------------------------------------------------------- CRUD


def create(
    conn: sqlite3.Connection,
    *,
    description: str,
    amount_cents: int,
    day: int,
    frequency: str = "monthly",
    interval: int = 1,
    account: ledger.Account | None = None,
    category: ledger.Category | None = None,
    start: date | None = None,
    end: date | None = None,
    pattern: str | None = None,
    tolerance_pct: int = 15,
) -> Recurrence:
    if not description.strip():
        raise RecurrenceError("descrição vazia")
    if amount_cents == 0:
        raise RecurrenceError("o valor não pode ser zero")
    if frequency not in FREQUENCY_LABELS:
        raise RecurrenceError("frequência deve ser semanal, mensal ou anual")
    if frequency == "weekly" and not 0 <= day <= 6:
        raise RecurrenceError("no semanal, o dia é da semana: 0 = segunda ... 6 = domingo")
    if frequency != "weekly" and not 1 <= day <= 31:
        raise RecurrenceError("dia do mês deve estar entre 1 e 31")
    if interval < 1:
        raise RecurrenceError("intervalo deve ser 1 ou mais")
    start = start or date.today().replace(day=1)
    if end and end < start:
        raise RecurrenceError("a data final é anterior à inicial")
    month = start.month if frequency == "yearly" else None
    cur = conn.execute(
        """INSERT INTO recurrences (description, amount_cents, account_id, category_id, frequency,
               interval, day, month, start_date, end_date, match_pattern, tolerance_pct)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            description.strip(),
            amount_cents,
            account.id if account else None,
            category.id if category else None,
            frequency,
            interval,
            day,
            month,
            start.isoformat(),
            end.isoformat() if end else None,
            name_key(pattern) if pattern else None,
            tolerance_pct,
        ),
    )
    return get(conn, cur.lastrowid)


def get(conn: sqlite3.Connection, rec_id: int) -> Recurrence:
    r = conn.execute("SELECT * FROM recurrences WHERE id = ?", (rec_id,)).fetchone()
    if r is None:
        raise RecurrenceError(f"recorrência {rec_id} não encontrada")
    return _row(r)


def list_all(conn: sqlite3.Connection, *, include_inactive: bool = False) -> list[Recurrence]:
    sql = "SELECT * FROM recurrences"
    if not include_inactive:
        sql += " WHERE active = 1"
    return [_row(r) for r in conn.execute(sql + " ORDER BY day, description")]


_UNSET = object()


def update(
    conn: sqlite3.Connection,
    rec_id: int,
    *,
    description: str | None = None,
    amount_cents: int | None = None,
    day: int | None = None,
    account: ledger.Account | object | None = _UNSET,
    pattern: str | None = None,
    tolerance_pct: int | None = None,
) -> Recurrence:
    """Ajusta uma recorrência e refaz as ligações com o extrato (padrão, conta ou valor mudam
    quais lançamentos a pagam)."""
    rec = get(conn, rec_id)
    changes: dict[str, object] = {}
    if description is not None:
        if not description.strip():
            raise RecurrenceError("descrição vazia")
        changes["description"] = description.strip()
    if amount_cents is not None:
        if amount_cents == 0:
            raise RecurrenceError("o valor não pode ser zero")
        changes["amount_cents"] = amount_cents
    if day is not None:
        if not 1 <= day <= 31:
            raise RecurrenceError("dia deve estar entre 1 e 31")
        changes["day"] = day
    if account is not _UNSET:
        changes["account_id"] = account.id if isinstance(account, ledger.Account) else None
    if pattern is not None:
        key = name_key(pattern)
        if not key:
            raise RecurrenceError("padrão vazio")
        changes["match_pattern"] = key
    if tolerance_pct is not None:
        changes["tolerance_pct"] = tolerance_pct
    if not changes:
        return rec
    cols = ", ".join(f"{k} = ?" for k in changes)
    conn.execute(f"UPDATE recurrences SET {cols} WHERE id = ?", [*changes.values(), rec.id])
    conn.execute("UPDATE transactions SET recurrence_id = NULL WHERE recurrence_id = ?", (rec.id,))
    match(conn)
    return get(conn, rec.id)


def delete(conn: sqlite3.Connection, rec_id: int) -> Recurrence:
    rec = get(conn, rec_id)
    conn.execute("UPDATE transactions SET recurrence_id = NULL WHERE recurrence_id = ?", (rec_id,))
    conn.execute("DELETE FROM recurrences WHERE id = ?", (rec_id,))
    return rec


# --------------------------------------------------------------------------- calendário


def occurrences(rec: Recurrence, start: date, end: date) -> list[date]:
    """Datas previstas da recorrência entre `start` e `end` (inclusive)."""
    out: list[date] = []
    last = min(end, rec.end_date) if rec.end_date else end
    if rec.frequency == "weekly":
        first = rec.start_date + timedelta(days=(rec.day - rec.start_date.weekday()) % 7)
        step = timedelta(weeks=rec.interval)
        d = first
        while d <= last:
            if d >= start:
                out.append(d)
            d += step
        return out
    months = 12 * rec.interval if rec.frequency == "yearly" else rec.interval
    anchor_month = rec.month if rec.frequency == "yearly" else rec.start_date.month
    year = rec.start_date.year
    if rec.frequency == "yearly" and anchor_month < rec.start_date.month:
        year += 1
    d = add_months(date(year, anchor_month, 1), 0, day=rec.day)
    if d < rec.start_date:
        d = add_months(d.replace(day=1), months, day=rec.day)
    k = 0
    base = d.replace(day=1)
    while d <= last:
        if d >= start:
            out.append(d)
        k += 1
        d = add_months(base, k * months, day=rec.day)
    return out


# --------------------------------------------------------------------------- conciliação


def _amount_ok(rec: Recurrence, cents: int) -> bool:
    if (cents > 0) != (rec.amount_cents > 0):
        return False
    tol = abs(rec.amount_cents) * rec.tolerance_pct / 100
    return abs(abs(cents) - abs(rec.amount_cents)) <= tol


def match(conn: sqlite3.Connection, *, today: date | None = None) -> int:
    """Liga lançamentos soltos às ocorrências das recorrências. Devolve quantos ligou."""
    today = today or date.today()
    linked = 0
    for rec in list_all(conn):
        window = MATCH_WINDOW_DAYS[rec.frequency]
        start = rec.start_date - timedelta(days=window)
        params: list = [start.isoformat(), (today + timedelta(days=window)).isoformat()]
        where = "date BETWEEN ? AND ? AND status <> 'projected' AND transfer_id IS NULL"
        if rec.account_id:
            where += " AND account_id = ?"
            params.append(rec.account_id)
        candidates = [
            r
            for r in conn.execute(
                f"""SELECT id, date, amount_cents, description, counterparty, recurrence_id,
                           category_source FROM transactions WHERE {where}""",
                params,
            )
            if (r["recurrence_id"] in (None, rec.id))
            and _amount_ok(rec, r["amount_cents"])
            and rec.pattern in name_key(f"{r['description']} {r['counterparty'] or ''}")
        ]
        taken = {r["id"] for r in candidates if r["recurrence_id"] == rec.id}
        for occ in occurrences(rec, start, today + timedelta(days=window)):
            near = [
                r for r in candidates if abs((date.fromisoformat(r["date"]) - occ).days) <= window
            ]
            if any(r["id"] in taken for r in near):
                continue
            free = [r for r in near if r["id"] not in taken]
            if not free:
                continue
            best = min(free, key=lambda r: abs((date.fromisoformat(r["date"]) - occ).days))
            taken.add(best["id"])
            conn.execute(
                "UPDATE transactions SET recurrence_id = ? WHERE id = ?", (rec.id, best["id"])
            )
            if rec.category_id and best["category_source"] in ("none", "provider"):
                conn.execute(
                    "UPDATE transactions SET category_id = ?, category_source = 'rule' "
                    "WHERE id = ?",
                    (rec.category_id, best["id"]),
                )
            linked += 1
    return linked


def status(
    conn: sqlite3.Connection, rec: Recurrence, *, today: date | None = None
) -> RecurrenceStatus:
    today = today or date.today()
    window = MATCH_WINDOW_DAYS[rec.frequency]
    paid = [
        (date.fromisoformat(r["date"]), r["amount_cents"])
        for r in conn.execute(
            "SELECT date, amount_cents FROM transactions WHERE recurrence_id = ? ORDER BY date",
            (rec.id,),
        )
    ]
    overdue = []
    lookback = max(rec.start_date, today - timedelta(days=95))
    for occ in occurrences(rec, lookback, today - timedelta(days=window + 1)):
        if not any(abs((d - occ).days) <= window for d, _ in paid):
            overdue.append(occ)
    upcoming = occurrences(rec, today, add_months(today, 13))
    next_due = next(
        (o for o in upcoming if not any(abs((d - o).days) <= window for d, _ in paid)), None
    )
    return RecurrenceStatus(
        recurrence=rec,
        last_paid=paid[-1][0] if paid else None,
        last_amount_cents=paid[-1][1] if paid else None,
        next_due=next_due,
        overdue=overdue,
    )


# --------------------------------------------------------------------------- sugestões

_DIGITS = re.compile(r"\d+")


def _suggest_key(description: str, counterparty: str | None) -> str:
    text = counterparty or description
    return _DIGITS.sub("", name_key(text)).split("|")[0].strip(" -*.")


def _recent_run(months: list[str], today: date) -> list[str]:
    """Sequência final de meses consecutivos ("AAAA-MM"), desde que chegue ao mês passado
    ou ao atual (recorrência ainda ativa)."""

    def idx(m: str) -> int:
        return int(m[:4]) * 12 + int(m[5:]) - 1

    now = today.year * 12 + today.month - 1
    if not months or idx(months[-1]) < now - 1:
        return []
    run = [months[-1]]
    for m in reversed(months[:-1]):
        if idx(run[0]) - idx(m) != 1:
            break
        run.insert(0, m)
    return run


IGNORED_KEY = "recorrencias_ignoradas"
ANNOUNCED_KEY = "recorrencias_avisadas"


def _key_set(conn: sqlite3.Connection, setting: str) -> set[str]:
    raw = ledger.get_setting(conn, setting)
    return set(json.loads(raw)) if raw else set()


def _save_key_set(conn: sqlite3.Connection, setting: str, keys: set[str]) -> None:
    ledger.set_setting(conn, setting, json.dumps(sorted(keys), ensure_ascii=False))


def ignore(conn: sqlite3.Connection, suggestions: list[Suggestion]) -> None:
    """Esconde sugestões para sempre (ex.: um Pix que se repetiu por acaso)."""
    _save_key_set(conn, IGNORED_KEY, _key_set(conn, IGNORED_KEY) | {s.key for s in suggestions})


def clear_ignored(conn: sqlite3.Connection) -> int:
    n = len(_key_set(conn, IGNORED_KEY))
    _save_key_set(conn, IGNORED_KEY, set())
    return n


def mark_announced(conn: sqlite3.Connection, suggestions: list[Suggestion]) -> None:
    _save_key_set(conn, ANNOUNCED_KEY, _key_set(conn, ANNOUNCED_KEY) | {s.key for s in suggestions})


def new_suggestions(conn: sqlite3.Connection, *, today: date | None = None) -> list[Suggestion]:
    """Sugestões ainda não avisadas. Quem chama decide se marca como avisadas."""
    announced = _key_set(conn, ANNOUNCED_KEY)
    return [s for s in suggest(conn, today=today) if s.key not in announced]


def suggest(conn: sqlite3.Connection, *, today: date | None = None) -> list[Suggestion]:
    """Procura no histórico dos últimos 6 meses lançamentos que se repetem todo mês com valor
    parecido (variação ≤ 15%) e ainda não viraram recorrência."""
    today = today or date.today()
    since = add_months(today.replace(day=1), -6)
    rows = conn.execute(
        """SELECT t.account_id, t.date, t.amount_cents, t.description, t.counterparty,
                  t.category_id FROM transactions t
           LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.date >= ? AND t.transfer_id IS NULL AND t.recurrence_id IS NULL
             AND t.status = 'posted' AND t.installment_total IS NULL
             AND COALESCE(c.kind, '') <> 'transfer'""",
        (since.isoformat(),),
    ).fetchall()
    groups: dict[tuple, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        key = _suggest_key(r["description"], r["counterparty"])
        if len(key) >= 3:
            groups[(r["account_id"], key, r["amount_cents"] > 0)].append(r)

    existing = [rec.pattern for rec in list_all(conn)]
    ignored = _key_set(conn, IGNORED_KEY)
    out = []
    for (account_id, key, _), items in groups.items():
        by_month: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for r in items:
            by_month[r["date"][:7]].append(r)
        if any(len(v) > 1 for v in by_month.values()):
            continue  # recorrência mensal: uma vez por mês
        run = _recent_run(sorted(by_month), today)
        if len(run) < MIN_SUGGEST_MONTHS:
            continue
        items = [r for m in run for r in by_month[m]]
        amounts = [abs(r["amount_cents"]) for r in items]
        if max(amounts) > min(amounts) * 1.15:
            continue
        if any(p in key or key in p for p in existing):
            continue
        latest = max(items, key=lambda r: r["date"])
        cats = [r["category_id"] for r in items if r["category_id"]]
        out.append(
            Suggestion(
                description=latest["description"].split("|")[0].strip(),
                pattern=key,
                amount_cents=int(statistics.median(r["amount_cents"] for r in items)),
                day=int(statistics.median(int(r["date"][8:]) for r in items)),
                months=len(run),
                start=date.fromisoformat(run[0] + "-01"),
                account_id=account_id,
                category_id=max(set(cats), key=cats.count) if cats else None,
            )
        )
    out = [s for s in out if s.key not in ignored]
    out.sort(key=lambda s: (-s.months, s.amount_cents))
    return out


def accept(conn: sqlite3.Connection, s: Suggestion, *, today: date | None = None) -> Recurrence:
    today = today or date.today()
    rec = create(
        conn,
        description=s.description,
        amount_cents=s.amount_cents,
        day=s.day,
        account=ledger.get_account(conn, s.account_id),
        category=(
            next((c for c in ledger.list_categories(conn) if c.id == s.category_id), None)
            if s.category_id
            else None
        ),
        start=s.start,
        pattern=s.pattern,
    )
    match(conn, today=today)
    return rec
