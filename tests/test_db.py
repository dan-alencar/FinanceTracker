import sqlite3
import stat

import pytest

from financetracker.db import connect, latest_version, migrate


def test_fresh_db_is_fully_migrated(conn):
    assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_version()
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"accounts", "categories", "transactions", "settings"} <= tables


def test_migrate_is_idempotent(conn):
    v = migrate(conn)
    assert migrate(conn) == v
    assert conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 18


def test_file_permissions(tmp_path):
    path = tmp_path / "sub" / "ft.db"
    connect(path).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def _insert(conn, account_id=1, when="2026-01-01", cents=1, source="manual", external_id=None):
    conn.execute(
        "INSERT INTO transactions "
        "(account_id, date, amount_cents, description, source, external_id) "
        "VALUES (?, ?, ?, 'x', ?, ?)",
        (account_id, when, cents, source, external_id),
    )


def test_constraints(conn):
    conn.execute("INSERT INTO accounts (name, name_key, kind) VALUES ('A', 'a', 'checking')")
    with pytest.raises(sqlite3.IntegrityError):  # data fora do formato ISO
        _insert(conn, when="2026-1-1")
    with pytest.raises(sqlite3.IntegrityError):  # valor zero
        _insert(conn, cents=0)
    with pytest.raises(sqlite3.IntegrityError):  # chave estrangeira
        _insert(conn, account_id=99)
    # (source, external_id) é único, mas vários NULL são permitidos
    _insert(conn)
    _insert(conn)
    _insert(conn, source="pluggy", external_id="abc")
    with pytest.raises(sqlite3.IntegrityError):
        _insert(conn, when="2026-01-02", source="pluggy", external_id="abc")
