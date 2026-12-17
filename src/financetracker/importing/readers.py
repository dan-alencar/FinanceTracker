from __future__ import annotations

from pathlib import Path

from .csv_reader import detect_csv, parse_generic_csv, parse_nubank_cartao, parse_nubank_conta
from .models import ImportError_, ParsedStatement
from .ofx import is_ofx, parse_ofx

FORMATS = {
    "ofx": "OFX (BB e a maioria dos bancos)",
    "nubank-conta": "CSV da conta Nubank (Data, Valor, Identificador, Descrição)",
    "nubank-cartao": "CSV da fatura Nubank (date, title, amount)",
    "csv": "CSV genérico (colunas data, valor, descrição)",
}


def detect_format(path: Path, data: bytes) -> str:
    if path.suffix.lower() in {".ofx", ".qfx"} or is_ofx(data):
        return "ofx"
    if path.suffix.lower() in {".csv", ".txt"}:
        return detect_csv(data)
    raise ImportError_(
        f"formato não reconhecido para {path.name}; use --formato ({', '.join(FORMATS)})"
    )


def read_statement(path: Path, fmt: str = "auto", *, invert_sign: bool = False) -> ParsedStatement:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ImportError_(f"não consegui ler {path}: {exc.strerror}") from None
    if fmt == "auto":
        fmt = detect_format(path, data)
    if fmt not in FORMATS:
        raise ImportError_(f"formato desconhecido: {fmt!r} (use: {', '.join(FORMATS)})")
    if fmt == "ofx":
        st = parse_ofx(data)
    elif fmt == "nubank-conta":
        st = parse_nubank_conta(data)
    elif fmt == "nubank-cartao":
        st = parse_nubank_cartao(data)
    else:
        st = parse_generic_csv(data, invert_sign=invert_sign)
    if invert_sign and fmt != "csv":
        for tx in st.transactions:
            tx.amount_cents = -tx.amount_cents
    return st
