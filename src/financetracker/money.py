"""Dinheiro em centavos inteiros: conversão de/para o formato brasileiro."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

_THOUSANDS_ONLY = re.compile(r"^\d{1,3}(\.\d{3})+$")


class MoneyError(ValueError):
    pass


def parse_brl(text: str) -> int:
    """Converte texto em centavos.

    Aceita "35,90", "35.90", "1.234,56", "1,234.56", "R$ 1.234", "-10", "+5,5".
    Com os dois separadores, o último é o decimal. Só com ponto, "1.234" é milhar
    e "35.9" é decimal.
    """
    raw = text.strip().replace("R$", "").replace(" ", "").replace("\u00a0", "")
    if not raw:
        raise MoneyError("valor vazio")
    sign = -1 if raw.startswith("-") else 1
    raw = raw.lstrip("+-")

    if "," in raw and "." in raw:
        decimal_sep = "," if raw.rfind(",") > raw.rfind(".") else "."
        thousands_sep = "." if decimal_sep == "," else ","
        raw = raw.replace(thousands_sep, "").replace(decimal_sep, ".")
    elif "," in raw:
        if raw.count(",") > 1:
            raise MoneyError(f"valor inválido: {text!r}")
        raw = raw.replace(",", ".")
    elif "." in raw and _THOUSANDS_ONLY.match(raw):
        raw = raw.replace(".", "")

    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise MoneyError(f"valor inválido: {text!r}") from None
    if value != value.quantize(Decimal("0.01")):
        raise MoneyError(f"mais de duas casas decimais: {text!r}")
    return sign * int(value * 100)


def format_brl(cents: int, *, signed: bool = False) -> str:
    """3590 -> 'R$ 35,90'; -123456 -> '-R$ 1.234,56'. signed=True força '+' nos positivos."""
    sign = "-" if cents < 0 else ("+" if signed and cents > 0 else "")
    reais, centavos = divmod(abs(cents), 100)
    inteiro = f"{reais:,}".replace(",", ".")
    return f"{sign}R$ {inteiro},{centavos:02d}"
