"""Metas de economia: valor alvo, prazo e progresso.

O progresso vem do saldo de uma conta vinculada (ex.: reserva de emergência numa conta de
investimento) ou, sem conta, da soma dos aportes registrados à mão.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from . import ledger
from .text import name_key


class GoalError(ledger.LedgerError):
    pass


@dataclass(frozen=True)
class Goal:
    id: int
    name: str
    target_cents: int
    deadline: date | None
    account_id: int | None


@dataclass
class GoalProgress:
    goal: Goal
    saved_cents: int
    months_left: int | None

    @property
    def pct(self) -> float:
        return min(100.0, 100 * max(self.saved_cents, 0) / self.goal.target_cents)

    @property
    def remaining_cents(self) -> int:
        return max(0, self.goal.target_cents - self.saved_cents)

    @property
    def monthly_needed_cents(self) -> int | None:
        if self.months_left is None or self.remaining_cents == 0:
            return None
        return -(-self.remaining_cents // max(self.months_left, 1))  # arredonda para cima

    @property
    def done(self) -> bool:
        return self.remaining_cents == 0


def _goal(r: sqlite3.Row) -> Goal:
    return Goal(
        id=r["id"],
        name=r["name"],
        target_cents=r["target_cents"],
        deadline=date.fromisoformat(r["deadline"]) if r["deadline"] else None,
        account_id=r["account_id"],
    )


def create(
    conn: sqlite3.Connection,
    name: str,
    target_cents: int,
    *,
    deadline: date | None = None,
    account: ledger.Account | None = None,
) -> Goal:
    if not name.strip():
        raise GoalError("nome vazio")
    if target_cents <= 0:
        raise GoalError("o valor alvo deve ser positivo")
    try:
        cur = conn.execute(
            "INSERT INTO goals (name, name_key, target_cents, deadline, account_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                name.strip(),
                name_key(name),
                target_cents,
                deadline.isoformat() if deadline else None,
                account.id if account else None,
            ),
        )
    except sqlite3.IntegrityError:
        raise GoalError(f"já existe uma meta chamada {name!r}") from None
    return get(conn, cur.lastrowid)


def get(conn: sqlite3.Connection, goal_id: int) -> Goal:
    r = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
    if r is None:
        raise GoalError(f"meta {goal_id} não encontrada")
    return _goal(r)


def list_all(conn: sqlite3.Connection) -> list[Goal]:
    return [
        _goal(r)
        for r in conn.execute("SELECT * FROM goals WHERE archived = 0 ORDER BY deadline, name")
    ]


def find(conn: sqlite3.Connection, query: str) -> Goal:
    if query.isdigit():
        return get(conn, int(query))
    key = name_key(query)
    matches = [g for g in list_all(conn) if name_key(g.name).startswith(key)]
    exact = [g for g in matches if name_key(g.name) == key]
    if exact:
        return exact[0]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise GoalError(f"meta {query!r} não encontrada")
    raise GoalError(f"{query!r} é ambíguo: " + ", ".join(g.name for g in matches))


def contribute(
    conn: sqlite3.Connection, goal: Goal, amount_cents: int, when: date, note: str | None = None
) -> None:
    if goal.account_id:
        raise GoalError(
            "esta meta acompanha o saldo de uma conta: transfira para a conta "
            "(ft transferir ... --para CONTA)"
        )
    if amount_cents == 0:
        raise GoalError("o valor não pode ser zero")
    conn.execute(
        "INSERT INTO goal_contributions (goal_id, date, amount_cents, note) VALUES (?, ?, ?, ?)",
        (goal.id, when.isoformat(), amount_cents, note),
    )


def delete(conn: sqlite3.Connection, goal: Goal) -> None:
    conn.execute("DELETE FROM goal_contributions WHERE goal_id = ?", (goal.id,))
    conn.execute("DELETE FROM goals WHERE id = ?", (goal.id,))


def progress(conn: sqlite3.Connection, goal: Goal, *, today: date | None = None) -> GoalProgress:
    today = today or date.today()
    if goal.account_id:
        balances = dict((a.id, b) for a, b in ledger.account_balances(conn, as_of=today))
        saved = balances.get(goal.account_id, 0)
    else:
        saved = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM goal_contributions WHERE goal_id = ?",
            (goal.id,),
        ).fetchone()[0]
    months_left = None
    if goal.deadline:
        months_left = max(
            0, (goal.deadline.year - today.year) * 12 + goal.deadline.month - today.month
        )
    return GoalProgress(goal, saved, months_left)
