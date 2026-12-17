"""CSV: exportações do Nubank (conta e cartão) e um modo genérico por nome de coluna."""

from __future__ import annotations

import csv
import io
from datetime import date

from ..dates import DateError, parse_date
from ..money import MoneyError, parse_brl
from ..text import name_key
from .models import ImportedTx, ImportError_, ParsedStatement, decimal_to_cents
from .ofx import decode

_SKIP_DESCRIPTIONS = {"saldo", "saldo anterior", "saldo do dia", "s a l d o", "saldo final"}

# Cabeçalhos (normalizados) que identificam cada exportação do Nubank.
NUBANK_CONTA = {"data", "valor", "identificador", "descricao"}
NUBANK_CARTAO = {"date", "title", "amount"}

_DATE_COLS = ("data", "date", "data lancamento", "data do lancamento", "dt")
_AMOUNT_COLS = ("valor", "amount", "valor (r$)", "valor r$", "quantia")
_DESC_COLS = ("descricao", "title", "lancamento", "historico", "detalhes", "description", "memo")
_ID_COLS = ("identificador", "id", "fitid", "n documento", "no documento", "documento")
_KIND_COLS = ("tipo lancamento", "tipo", "natureza")


def _rows(data: bytes) -> tuple[list[str], list[dict[str, str]]]:
    text = decode(data).lstrip("\ufeff")
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        raise ImportError_("CSV vazio")
    header = [name_key(c) for c in rows[0]]
    return header, [dict(zip(header, (c.strip() for c in r), strict=False)) for r in rows[1:]]


def detect_csv(data: bytes) -> str:
    header, _ = _rows(data)
    cols = set(header)
    if cols >= NUBANK_CONTA:
        return "nubank-conta"
    if cols >= NUBANK_CARTAO:
        return "nubank-cartao"
    return "csv"


def _pick(
    header: list[str], options: tuple[str, ...], what: str, required: bool = True
) -> str | None:
    for opt in options:
        if opt in header:
            return opt
    if required:
        raise ImportError_(
            f"não achei a coluna de {what} no CSV (colunas: {', '.join(header)}). "
            f"Nomes aceitos: {', '.join(options)}"
        )
    return None


def _date(text: str) -> date:
    try:
        return parse_date(text.split(" ")[0])
    except DateError:
        raise ImportError_(f"data inválida no CSV: {text!r}") from None


def _skip(desc: str, statement: ParsedStatement) -> bool:
    if name_key(desc) in _SKIP_DESCRIPTIONS:
        statement.skipped.append(desc)
        return True
    return False


def parse_nubank_conta(data: bytes) -> ParsedStatement:
    """Data,Valor,Identificador,Descrição — dd/mm/aaaa, valor com ponto e sinal (saída negativa)."""
    _, rows = _rows(data)
    st = ParsedStatement(
        format="nubank-conta", transactions=[], is_credit_card=False, currency="BRL"
    )
    for r in rows:
        desc = " ".join(r.get("descricao", "").split())
        cents = decimal_to_cents(r["valor"])
        if cents == 0 or _skip(desc, st):
            continue
        st.transactions.append(
            ImportedTx(
                _date(r["data"]),
                cents,
                desc or "lançamento",
                external_id=r.get("identificador") or None,
                raw=r,
            )
        )
    return st


def parse_nubank_cartao(data: bytes) -> ParsedStatement:
    """date,title,amount — aaaa-mm-dd; compra positiva e pagamento negativo (invertidos aqui)."""
    _, rows = _rows(data)
    st = ParsedStatement(
        format="nubank-cartao", transactions=[], is_credit_card=True, currency="BRL"
    )
    for r in rows:
        desc = " ".join(r.get("title", "").split())
        cents = -decimal_to_cents(r["amount"])
        if cents == 0 or _skip(desc, st):
            continue
        st.transactions.append(ImportedTx(_date(r["date"]), cents, desc or "lançamento", raw=r))
    return st


def parse_generic_csv(data: bytes, *, invert_sign: bool = False) -> ParsedStatement:
    """Colunas reconhecidas pelo nome. Valor no padrão brasileiro ou internacional;
    se houver coluna de tipo com 'débito/saída' ou 'D', o valor vira saída."""
    header, rows = _rows(data)
    c_date = _pick(header, _DATE_COLS, "data")
    c_amount = _pick(header, _AMOUNT_COLS, "valor")
    c_desc = _pick(header, _DESC_COLS, "descrição")
    c_id = _pick(header, _ID_COLS, "id", required=False)
    c_kind = _pick(header, _KIND_COLS, "tipo", required=False)
    st = ParsedStatement(format="csv", transactions=[])
    for r in rows:
        desc = " ".join((r.get(c_desc) or "").split())
        raw_amount = r.get(c_amount) or ""
        if not raw_amount or _skip(desc, st):
            continue
        try:
            cents = parse_brl(raw_amount)
        except MoneyError:
            raise ImportError_(f"valor inválido no CSV: {raw_amount!r}") from None
        kind = name_key(r.get(c_kind) or "") if c_kind else ""
        if kind in {"d", "debito", "saida", "despesa"}:
            cents = -abs(cents)
        elif kind in {"c", "credito", "entrada", "receita"}:
            cents = abs(cents)
        if invert_sign:
            cents = -cents
        if cents == 0:
            continue
        st.transactions.append(
            ImportedTx(
                _date(r[c_date]),
                cents,
                desc or "lançamento",
                external_id=(r.get(c_id) or None) if c_id else None,
                raw=r,
            )
        )
    return st
