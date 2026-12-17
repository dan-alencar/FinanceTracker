"""Leitor de OFX tolerante: SGML (OFX 1.x, comum nos bancos brasileiros, inclusive o BB)
e XML (OFX 2.x). Só extrai o necessário: conta, moeda e <STMTTRN>.
"""

from __future__ import annotations

import re
from datetime import date

from ..text import name_key
from .models import ImportedTx, ImportError_, ParsedStatement, decimal_to_cents

_BLOCK = re.compile(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|(?=</BANKTRANLIST>))", re.S | re.I)
_LEAF = re.compile(r"<([A-Z0-9.]+)>([^<\r\n]*)", re.I)
_SKIP_DESCRIPTIONS = {"saldo", "saldo anterior", "saldo do dia", "s a l d o", "saldo final"}


def decode(data: bytes) -> str:
    head = data[:2048].decode("ascii", errors="ignore").upper()
    encodings = ["utf-8"]
    if "CHARSET:1252" in head or "WINDOWS-1252" in head or "ISO-8859-1" in head:
        encodings.insert(0, "cp1252")
    for enc in [*encodings, "cp1252"]:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _leaves(block: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for tag, value in _LEAF.findall(block):
        value = value.strip()
        if value:
            out.setdefault(tag.upper(), value)
    return out


def _ofx_date(text: str) -> date:
    digits = re.match(r"\d{8}", text or "")
    if not digits:
        raise ImportError_(f"data inválida no OFX: {text!r}")
    s = digits.group(0)
    try:
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        raise ImportError_(f"data inválida no OFX: {text!r}") from None


def _clean(text: str | None) -> str:
    return " ".join((text or "").replace("&amp;", "&").split())


def is_ofx(data: bytes) -> bool:
    head = data[:4096].decode("ascii", errors="ignore").upper()
    return "OFXHEADER" in head or "<OFX>" in head


def parse_ofx(data: bytes) -> ParsedStatement:
    text = decode(data)
    upper = text.upper()
    if "<OFX>" not in upper:
        raise ImportError_("arquivo não parece ser OFX (sem a tag <OFX>)")
    is_card = "<CCSTMTRS>" in upper or "<CCACCTFROM>" in upper
    header = _leaves(text[: upper.find("<BANKTRANLIST>")] if "<BANKTRANLIST>" in upper else text)
    statement = ParsedStatement(
        format="ofx",
        transactions=[],
        is_credit_card=is_card,
        account_number=header.get("ACCTID"),
        currency=header.get("CURDEF"),
    )
    for block in _BLOCK.findall(text):
        f = _leaves(block)
        if "TRNAMT" not in f or "DTPOSTED" not in f:
            continue
        cents = decimal_to_cents(f["TRNAMT"])
        name, memo = _clean(f.get("NAME")), _clean(f.get("MEMO"))
        if name and memo and name_key(memo) not in name_key(name):
            description = f"{name} - {memo}"
        else:
            description = name or memo or f.get("TRNTYPE", "lançamento")
        if cents == 0 or name_key(description) in _SKIP_DESCRIPTIONS:
            statement.skipped.append(description)
            continue
        statement.transactions.append(
            ImportedTx(
                date=_ofx_date(f["DTPOSTED"]),
                amount_cents=cents,  # OFX já usa a ótica do titular: saída negativa
                description=description,
                external_id=f.get("FITID"),
                raw=f,
            )
        )
    if not statement.transactions and not statement.skipped:
        raise ImportError_("nenhum lançamento (<STMTTRN>) encontrado no OFX")
    return statement
