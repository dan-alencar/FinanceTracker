"""O anão guardião do tesouro: humor (função pura) e sprites ASCII.

O mascote só reage (sem texto): a expressão e a animação mudam conforme o estado das finanças.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date
from enum import Enum

from . import budget, projection, recurrences


class Mood(Enum):
    HAPPY = "contente"
    NEUTRAL = "neutro"
    WORRIED = "preocupado"
    MINING = "minerando"
    SLEEPING = "dormindo"


@dataclass(frozen=True)
class Snapshot:
    """O que o anão observa. Montado a partir do banco por `snapshot()`."""

    negative_accounts: int = 0  # contas correntes/poupança/dinheiro no vermelho
    uncategorized: int = 0  # lançamentos sem categoria nos últimos 30 dias
    sync_error: bool = False
    consent_days_left: int | None = None
    has_data: bool = True
    overdue_recurrences: int = 0
    over_budget: int = 0  # categorias acima do limite no mês
    projected_negative: bool = False  # saldo disponível fica negativo nos próximos 30 dias


UNCATEGORIZED_WORRY = 20


def mood_for(s: Snapshot, *, syncing: bool = False, idle: bool = False) -> Mood:
    if syncing:
        return Mood.MINING
    if idle:
        return Mood.SLEEPING
    worried = (
        s.negative_accounts > 0
        or s.sync_error
        or (s.consent_days_left is not None and s.consent_days_left <= 15)
        or s.uncategorized >= UNCATEGORIZED_WORRY
        or s.overdue_recurrences > 0
        or s.over_budget > 0
        or s.projected_negative
    )
    if worried:
        return Mood.WORRIED
    if not s.has_data or s.uncategorized > 0:
        return Mood.NEUTRAL
    return Mood.HAPPY


def snapshot(conn: sqlite3.Connection, *, today: date | None = None) -> Snapshot:
    today = today or date.today()
    negative = conn.execute(
        """SELECT COUNT(*) FROM (
             SELECT a.opening_balance_cents + COALESCE(SUM(t.amount_cents), 0) AS bal
             FROM accounts a LEFT JOIN transactions t
               ON t.account_id = a.id AND t.status = 'posted' AND t.date <= ?
             WHERE a.archived = 0 AND a.kind IN ('checking', 'savings', 'cash')
             GROUP BY a.id) WHERE bal < 0""",
        (today.isoformat(),),
    ).fetchone()[0]
    uncategorized = conn.execute(
        "SELECT COUNT(*) FROM transactions WHERE category_id IS NULL "
        "AND date >= date(?, '-30 days')",
        (today.isoformat(),),
    ).fetchone()[0]
    items = conn.execute("SELECT last_sync_error, consent_expires_at FROM pluggy_items").fetchall()
    consent_days = [
        (date.fromisoformat(r["consent_expires_at"][:10]) - today).days
        for r in items
        if r["consent_expires_at"]
    ]
    has_data = conn.execute("SELECT EXISTS (SELECT 1 FROM transactions)").fetchone()[0] == 1
    overdue = sum(
        1
        for rec in recurrences.list_all(conn)
        if recurrences.status(conn, rec, today=today).overdue
    )
    return Snapshot(
        negative_accounts=negative,
        uncategorized=uncategorized,
        sync_error=any(r["last_sync_error"] for r in items),
        consent_days_left=min(consent_days) if consent_days else None,
        has_data=has_data,
        overdue_recurrences=overdue,
        over_budget=len(budget.summary(conn, today.strftime("%Y-%m")).over_budget)
        + _over_monthly_limit(conn),
        projected_negative=projection.project(conn, days=30, today=today).first_negative
        is not None,
    )


# --------------------------------------------------------------------------- sprites
# Arte original. Cada estado tem quadros de mesma altura e largura; o widget alterna entre eles.

_HAT = r"   ,/^\.   "

SPRITES: dict[Mood, list[str]] = {
    Mood.HAPPY: [
        "\n".join(
            [
                _HAT,
                "  (o   o)  ",
                "  |\\_^_/|  ",
                "  )WWWWW(  ",
                " /|  $  |\\ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
        "\n".join(
            [
                _HAT,
                "  (^   ^)  ",
                "  |\\_v_/|  ",
                " \\)WWWWW(/ ",
                "  |  $  |  ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
    ],
    Mood.NEUTRAL: [
        "\n".join(
            [
                _HAT,
                "  (o   o)  ",
                "  |\\_-_/|  ",
                "  )WWWWW(  ",
                " /|     |\\ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
        "\n".join(
            [
                _HAT,
                "  (-   -)  ",
                "  |\\_-_/|  ",
                "  )WWWWW(  ",
                " /|     |\\ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
    ],
    Mood.WORRIED: [
        "\n".join(
            [
                _HAT,
                "  (O   O)  ",
                "  |\\_~_/|  ",
                "  )WWWWW(  ",
                " /|  !  |\\ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
        "\n".join(
            [
                _HAT,
                "  (O   O); ",
                "  |\\_~_/|  ",
                "  )WWWWW(  ",
                " \\|  !  |/ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
    ],
    Mood.MINING: [
        "\n".join(
            [
                _HAT + "  ",
                "  (>   <) _T",
                "  |\\_o_/|/  ",
                "  )WWWWW/   ",
                " /|    /|   ",
                "  |_____|  *",
                "   d   b ** ",
            ]
        ),
        "\n".join(
            [
                _HAT + "__",
                "  (>   <)  |",
                "  |\\_o_/|_/ ",
                "  )WWWWW(   ",
                " /|     |   ",
                "  |_____|   ",
                "   d   b    ",
            ]
        ),
    ],
    Mood.SLEEPING: [
        "\n".join(
            [
                _HAT + " z",
                "  (-   -)  ",
                "  |\\_._/|  ",
                "  )WWWWW(  ",
                " /|     |\\ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
        "\n".join(
            [
                _HAT + "Z ",
                "  (-   -)  ",
                "  |\\_o_/|  ",
                "  )WWWWW(  ",
                " /|     |\\ ",
                "  |_____|  ",
                "   d   b   ",
            ]
        ),
    ],
}

COLORS = {
    Mood.HAPPY: "green",
    Mood.NEUTRAL: "yellow",
    Mood.WORRIED: "red",
    Mood.MINING: "cyan",
    Mood.SLEEPING: "blue",
}


def _over_monthly_limit(conn: sqlite3.Connection) -> int:
    from . import spending

    lim = spending.compute(conn)
    return int(lim is not None and lim.remaining_cents < 0)
