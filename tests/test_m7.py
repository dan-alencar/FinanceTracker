"""M7: configuração, backups (rotação, automático, antes de migrar, restauro), diagnóstico,
exportação e versão."""

from __future__ import annotations

import os
import sqlite3
import stat
from datetime import datetime, timedelta

import pytest
from typer.testing import CliRunner

from financetracker import backup, config, ledger
from financetracker.cli import app
from financetracker.db import connect, latest_version, schema_version

# --------------------------------------------------------------------------- config


def test_config_defaults_set_and_validation(tmp_path):
    assert config.get("backup.diarios") == 7
    assert config.get("tui.animacao") is True
    assert config.set_value("tui.animacao", "não") is False
    assert config.set_value("backup.pasta", "~/backups ft") == "~/backups ft"
    assert config.set_value("projecao.dias", "60") == 60
    assert config.get("tui.animacao") is False and config.get("projecao.dias") == 60
    eff = config.effective()
    assert eff["projecao.dias"] == (60, True) and eff["backup.mensais"] == (12, False)
    assert config.backup_dir() == config.Path("~/backups ft").expanduser()
    text = config.config_path().read_text()
    assert 'pasta = "~/backups ft"' in text and "animacao = false" in text
    with pytest.raises(config.ConfigError, match="desconhecida"):
        config.set_value("nada.disso", 1)
    with pytest.raises(config.ConfigError, match="inteiro"):
        config.set_value("backup.diarios", "muitos")
    with pytest.raises(config.ConfigError, match="sim/não"):
        config.set_value("tui.animacao", "talvez")
    config.config_path().write_text("[backup\nquebrado")
    with pytest.raises(config.ConfigError, match="TOML inválido"):
        config.get("backup.diarios")


# --------------------------------------------------------------------------- backup


@pytest.fixture
def db(db_file):
    conn = connect(db_file)
    ledger.create_account(conn, "Nubank", "checking", opening_balance_cents=12345)
    conn.close()
    return db_file


def test_create_verify_and_permissions(db):
    made = backup.create(db, reason="manual")
    assert made.path.parent == db.parent / "backups" and made.reason == "manual"
    assert stat.S_IMODE(made.path.stat().st_mode) == 0o600
    copy = sqlite3.connect(made.path)
    assert copy.execute("SELECT name FROM accounts").fetchone()[0] == "Nubank"
    copy.close()
    again = backup.create(db, reason="manual", now=made.taken_at)  # mesmo segundo
    assert again.path != made.path
    assert len(backup.list_backups()) == 2


def test_prune_grandfather_father_son(db):
    start = datetime(2026, 1, 1, 12)
    for k in range(120):  # um backup por dia durante 4 meses, 2 no último dia
        backup.create(db, reason="auto", now=start + timedelta(days=k))
    backup.create(db, reason="manual", now=start + timedelta(days=119, hours=5))
    removed = backup.prune(daily=3, weekly=2, monthly=3)
    kept = [b.taken_at for b in backup.list_backups()]
    assert len(kept) + len(removed) == 121
    newest = start + timedelta(days=119, hours=5)
    assert kept[0] == newest
    # 3 mais novos sempre; 3 dias distintos; 2 semanas; 3 meses
    days = {d.date() for d in kept}
    assert {newest.date() - timedelta(days=k) for k in range(3)} <= days
    months = {d.strftime("%Y-%m") for d in kept}
    assert {"2026-04", "2026-03", "2026-02"} <= months
    assert len(kept) <= 3 + 3 + 2 + 3
    assert backup.prune(daily=3, weekly=2, monthly=3) == []  # estável


def test_auto_backup_once_a_day_and_can_be_disabled(db):
    now = datetime(2026, 12, 17, 9)
    assert backup.auto(db, now=now) is not None
    assert backup.auto(db, now=now + timedelta(hours=5)) is None
    assert backup.auto(db, now=now + timedelta(hours=25)) is not None
    config.set_value("backup.automatico", "não")
    assert backup.auto(db, now=now + timedelta(days=3)) is None


def test_custom_backup_folder(db, tmp_path):
    config.set_value("backup.pasta", str(tmp_path / "nuvem"))
    made = backup.create(db)
    assert made.path.parent == tmp_path / "nuvem"


def test_restore_keeps_safety_copy(db):
    old = backup.create(db, reason="manual")
    conn = connect(db)
    ledger.create_account(conn, "Conta nova", "cash")
    conn.close()
    safety = backup.restore(old.path, db)
    assert safety.reason == "antes-restauro"
    conn = connect(db)
    assert [a.name for a in ledger.list_accounts(conn)] == ["Nubank"]
    conn.close()
    bad = db.parent / "lixo.db"
    bad.write_bytes(b"isto nao e sqlite" * 100)
    with pytest.raises(backup.BackupError, match="não é um banco válido"):
        backup.restore(bad, db)


def test_open_db_backs_up_before_migrating(db_file):
    conn = sqlite3.connect(db_file)  # banco "antigo", parado na v1
    from financetracker.db import _migrations

    conn.executescript(_migrations()[0][1] + "\nPRAGMA user_version = 1;")
    conn.close()
    assert schema_version(db_file) == 1
    backup.open_db(db_file).close()
    assert schema_version(db_file) == latest_version()
    # o backup antes da migração já vale como o backup do dia (sem duplicar)
    assert [b.reason for b in backup.list_backups()] == ["antes-v1"]
    pre = next(b for b in backup.list_backups() if b.reason == "antes-v1")
    assert schema_version(pre.path) == 1  # a cópia é do estado anterior


# --------------------------------------------------------------------------- CLI


def run(args, input=None):
    result = CliRunner().invoke(app, args, input=input)
    result.text = " ".join(result.output.split())
    return result


def test_cli_m7(db, tmp_path):
    r = run(["backup"])
    assert r.exit_code == 0 and "verificado" in r.text, r.text
    r = run(["backup", "ls"])
    assert "manual" in r.text and "auto" in r.text
    name = next(b.path.name for b in backup.list_backups() if b.reason == "manual")
    run(["conta", "criar", "Extra", "--tipo", "dinheiro"])
    assert run(["backup", "restaurar", name], input="n\n").exit_code == 1
    r = run(["backup", "restaurar", name, "--sim"])
    assert r.exit_code == 0 and "antes-restauro" in r.text
    assert "Extra" not in run(["conta", "ls"]).text
    assert run(["backup", "restaurar", "nao-existe.db", "--sim"]).exit_code == 1

    r = run(["config"])
    assert "backup.diarios" in r.text and "padrão" in r.text
    assert run(["config", "definir", "projecao.dias", "30"]).exit_code == 0
    assert run(["config", "definir", "projecao.dias", "x"]).exit_code == 1
    assert "em 30 dias" in run(["projecao"]).text

    r = run(["diagnostico"])
    assert (
        r.exit_code == 0 and f"schema v{latest_version()}" in r.text and "integridade: ok" in r.text
    )
    assert "permissões do banco: 0o600" in r.text

    run(["add", "12,50", "café", "-d", "01/12/2026"])
    out = tmp_path / "export.csv"
    r = run(["exportar", str(out)])
    assert r.exit_code == 0 and "1 lançamento" in r.text
    content = out.read_text(encoding="utf-8-sig").splitlines()
    assert content[0].startswith("id;data;valor;descrição")
    assert "2026-12-01;-12,50;café" in content[1]
    assert stat.S_IMODE(os.stat(out).st_mode) == 0o600

    r = run(["--version"])
    assert r.exit_code == 0 and r.text.startswith("financetracker ")


def test_default_backup_folder_is_next_to_the_db(monkeypatch):
    """A pasta padrão fica junto do banco (dados do usuário), nunca dentro do repositório."""
    monkeypatch.delenv("FT_DB", raising=False)
    assert config.backup_dir() == config.data_dir() / "backups"


def test_local_timestamp(monkeypatch):
    import time

    from financetracker.cli import _local_ts

    monkeypatch.setenv("TZ", "America/Sao_Paulo")
    time.tzset()
    try:
        assert _local_ts("2026-12-17T17:04:00+00:00") == "17/12/2026 14:04"
        assert _local_ts("2026-12-17 17:04:00") == "17/12/2026 14:04"  # datetime('now') do SQLite
        assert _local_ts(None) == "nunca"
    finally:
        monkeypatch.undo()
        time.tzset()
