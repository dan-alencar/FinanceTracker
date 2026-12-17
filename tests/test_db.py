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
    assert conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0] == 21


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


def test_upgrade_from_v1_keeps_data(tmp_path):
    from importlib import resources

    path = tmp_path / "v1.db"
    raw = sqlite3.connect(path)
    sql = (resources.files("financetracker.db") / "migrations" / "0001_inicial.sql").read_text()
    raw.executescript(sql + "\nPRAGMA user_version = 1;")
    raw.execute(
        "INSERT INTO accounts (name, name_key, kind) VALUES ('Nubank', 'nubank', 'checking')"
    )
    raw.execute(
        "INSERT INTO transactions (account_id, date, amount_cents, description, category_id) "
        "VALUES (1, '2026-12-01', -100, 'almoço', 1), (1, '2026-12-02', -200, 'x', NULL)"
    )
    raw.commit()
    raw.close()

    conn = connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == latest_version()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    rows = conn.execute(
        "SELECT t.description, c.name, t.category_source FROM transactions t "
        "LEFT JOIN categories c ON c.id = t.category_id ORDER BY t.id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [("almoço", "Alimentação", "manual"), ("x", None, "none")]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
