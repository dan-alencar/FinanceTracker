"""Datas em linguagem natural curta, no padrão brasileiro."""

from __future__ import annotations

import calendar
from datetime import date, timedelta


class DateError(ValueError):
    pass


def parse_date(text: str | None, *, today: date | None = None) -> date:
    """Aceita None/'hoje', 'ontem', 'anteontem', 'dd/mm', 'dd/mm/aa', 'dd/mm/aaaa', 'aaaa-mm-dd'.

    'dd/mm' sem ano usa o ano corrente; se a data cair no futuro, usa o ano anterior
    (lançar '28/12' no dia 02/01 significa dezembro passado).
    """
    today = today or date.today()
    if text is None:
        return today
    t = text.strip().lower()
    relative = {"hoje": 0, "ontem": 1, "anteontem": 2}
    if t in relative:
        return today - timedelta(days=relative[t])

    error = DateError(f"data inválida: {text!r} (use dd/mm, dd/mm/aaaa, hoje, ontem)")
    if "-" in t:
        try:
            return date.fromisoformat(t)
        except ValueError:
            raise error from None

    parts = t.split("/")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise error
    day, month = int(parts[0]), int(parts[1])
    infer_year = len(parts) == 2
    if infer_year:
        year = today.year
    elif len(parts[2]) == 2:
        year = 2000 + int(parts[2])
    elif len(parts[2]) == 4:
        year = int(parts[2])
    else:
        raise error
    try:
        d = date(year, month, day)
    except ValueError:
        raise error from None
    if infer_year and d > today:
        d = d.replace(year=today.year - 1)
    return d


def format_date(d: date | str) -> str:
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return d.strftime("%d/%m/%Y")


def add_months(d: date, months: int, *, day: int | None = None) -> date:
    """Soma meses mantendo o dia (ou `day`), limitado ao último dia do mês."""
    total = d.year * 12 + (d.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day or d.day, last))
