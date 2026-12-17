"""Conexão SQLite e migrações numeradas (PRAGMA user_version)."""

from __future__ import annotations

import os
import re
import sqlite3
from importlib import resources
from pathlib import Path

_MIGRATION_NAME = re.compile(r"^(\d{4})_[\w-]+\.sql$")


def _migrations() -> list[tuple[int, str]]:
    folder = resources.files(__package__) / "migrations"
    found = []
    for entry in folder.iterdir():
        m = _MIGRATION_NAME.match(entry.name)
        if m:
            found.append((int(m.group(1)), entry.read_text(encoding="utf-8")))
    found.sort()
    versions = [v for v, _ in found]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"migrações fora de sequência: {versions}")
    return found


def latest_version() -> int:
    return len(_migrations())


class MigrationError(RuntimeError):
    pass


def migrate(conn: sqlite3.Connection) -> int:
    """Aplica as migrações pendentes, cada uma numa transação. Retorna a versão final.

    Segue o procedimento do SQLite para alterar schema: chaves estrangeiras desligadas
    durante a migração (permite recriar tabelas) e `foreign_key_check` antes do COMMIT.
    """
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    pending = [(v, sql) for v, sql in _migrations() if v > current]
    if not pending:
        return current
    fk_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        for version, sql in pending:
            try:
                conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {version};")
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise MigrationError(
                        f"migração {version} quebrou chaves estrangeiras: {violations[:5]}"
                    )
                conn.execute("COMMIT")
            except (sqlite3.Error, MigrationError):
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            current = version
    finally:
        conn.execute(f"PRAGMA foreign_keys = {'ON' if fk_on else 'OFF'}")
    return current


def schema_version(path: Path | str) -> int:
    """Versão do schema de um banco existente, sem migrar (0 se não existe ou está vazio)."""
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return 0
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def connect(path: Path | str, *, create: bool = True) -> sqlite3.Connection:
    path = Path(path)
    if path != Path(":memory:"):
        if not path.exists():
            if not create:
                raise FileNotFoundError(path)
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.touch(mode=0o600)
        else:
            os.chmod(path, 0o600)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn
