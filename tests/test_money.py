import pytest

from financetracker.money import MoneyError, format_brl, parse_brl


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("35,90", 3590),
        ("35.90", 3590),
        ("35,9", 3590),
        ("35", 3500),
        ("0,01", 1),
        ("1.234,56", 123456),
        ("1,234.56", 123456),
        ("1.234", 123400),
        ("1.234.567", 123456700),
        ("R$ 1.234,56", 123456),
        ("-10", -1000),
        ("+5,5", 550),
        (" 7,00 ", 700),
    ],
)
def test_parse_brl(text, cents):
    assert parse_brl(text) == cents


# "1,234": só vírgula é sempre decimal, e três casas decimais é erro (não é milhar)
@pytest.mark.parametrize("text", ["", "abc", "1,2,3", "1,234", "35,999", "R$"])
def test_parse_brl_invalid(text):
    with pytest.raises(MoneyError):
        parse_brl(text)


@pytest.mark.parametrize(
    ("cents", "text"),
    [
        (0, "R$ 0,00"),
        (1, "R$ 0,01"),
        (3590, "R$ 35,90"),
        (123456, "R$ 1.234,56"),
        (-123456789, "-R$ 1.234.567,89"),
    ],
)
def test_format_brl(cents, text):
    assert format_brl(cents) == text


def test_format_brl_signed():
    assert format_brl(500, signed=True) == "+R$ 5,00"
    assert format_brl(-500, signed=True) == "-R$ 5,00"
    assert format_brl(0, signed=True) == "R$ 0,00"


@pytest.mark.parametrize("cents", [0, 1, 99, 100, 3590, 123456, 100000000])
def test_roundtrip(cents):
    assert parse_brl(format_brl(cents)) == cents
