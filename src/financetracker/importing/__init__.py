"""Importação de extratos: cada formato vira uma lista de ImportedTx, e o pipeline
(normalizar → deduplicar → categorizar → gravar) é o mesmo para todas as fontes."""

from .models import ImportedTx, ImportError_, ParsedStatement
from .pipeline import ImportResult, import_statement
from .readers import FORMATS, detect_format, read_statement

__all__ = [
    "FORMATS",
    "ImportError_",
    "ImportResult",
    "ImportedTx",
    "ParsedStatement",
    "detect_format",
    "import_statement",
    "read_statement",
]
