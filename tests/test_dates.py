from datetime import date

import pytest

from financetracker.dates import DateError, format_date, parse_date

TODAY = date(2026, 12, 17)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, TODAY),
        ("hoje", TODAY),
        ("Ontem", date(2026, 12, 16)),
        ("anteontem", date(2026, 12, 15)),
        ("15/12", date(2026, 12, 15)),
        ("28/12", date(2025, 12, 28)),  # sem ano e no futuro => ano anterior
        ("05/12/26", date(2026, 12, 5)),
        ("05/12/2025", date(2025, 12, 5)),
        ("2026-01-31", date(2026, 1, 31)),
        ("1/2", date(2026, 2, 1)),
    ],
)
def test_parse_date(text, expected):
    assert parse_date(text, today=TODAY) == expected


@pytest.mark.parametrize(
    "text", ["32/01", "31/02/2026", "amanha", "12/2026/01", "2026-13-01", "1/2/123"]
)
def test_parse_date_invalid(text):
    with pytest.raises(DateError):
        parse_date(text, today=TODAY)


def test_format_date():
    assert format_date(date(2026, 1, 5)) == "05/01/2026"
    assert format_date("2026-01-05") == "05/01/2026"
