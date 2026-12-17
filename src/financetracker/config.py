"""Caminhos do app. FT_DB sobrescreve o local do banco (útil em testes)."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_path

APP_NAME = "financetracker"


def data_dir() -> Path:
    return user_data_path(APP_NAME, appauthor=False)


def db_path() -> Path:
    override = os.environ.get("FT_DB")
    return Path(override).expanduser() if override else data_dir() / "ft.db"
