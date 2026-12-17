from __future__ import annotations

import unicodedata


def name_key(text: str) -> str:
    """Chave de busca: sem acentos, minúscula, espaços colapsados. 'Saúde ' -> 'saude'."""
    decomposed = unicodedata.normalize("NFKD", text)
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(no_accents.lower().split())
