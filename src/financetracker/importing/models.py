from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


class ImportError_(ValueError):
    """Arquivo ilegível ou em formato inesperado; a mensagem é para o usuário."""


@dataclass
class ImportedTx:
    """Lançamento já na convenção do app: centavos, sinal positivo = entra na conta."""

    date: date
    amount_cents: int
    description: str
    external_id: str | None = None  # id estável da fonte (FITID, Identificador, id Pluggy)
    counterparty: str | None = None
    mcc: str | None = None
    provider_category: str | None = None
    original_amount_cents: int | None = None
    original_currency: str | None = None
    card_last4: str | None = None
    status: str = "posted"
    raw: dict = field(default_factory=dict)


@dataclass
class ParsedStatement:
    format: str
    transactions: list[ImportedTx]
    is_credit_card: bool | None = None  # None = o arquivo não informa
    account_number: str | None = None
    currency: str | None = None
    skipped: list[str] = field(default_factory=list)  # linhas ignoradas (saldos etc.)


def decimal_to_cents(text: str) -> int:
    """'-35.90' / '-35,90' / '1234.5' -> centavos. Sem separador de milhar (formato de máquina)."""
    raw = text.strip().replace(",", ".")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ImportError_(f"valor inválido no arquivo: {text!r}") from None
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
