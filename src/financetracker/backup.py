"""Backups do banco com a API de backup do SQLite (cópia consistente mesmo com WAL).

Rotação estilo avô-pai-filho: mantém o mais recente de cada um dos últimos N dias, N semanas
e N meses. Os 3 backups mais novos nunca são apagados.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from . import config

_NAME = re.compile(r"^ft-(\d{8}-\d{6})(?:-([\w-]+))?\.db$")
ALWAYS_KEEP = 3
AUTO_INTERVAL = timedelta(hours=24)


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class BackupFile:
    path: Path
    taken_at: datetime
    reason: str | None
    size: int


def _parse(path: Path) -> BackupFile | None:
    m = _NAME.match(path.name)
    if not m:
        return None
    return BackupFile(
        path=path,
        taken_at=datetime.strptime(m.group(1), "%Y%m%d-%H%M%S"),
        reason=m.group(2),
        size=path.stat().st_size,
    )


def list_backups(folder: Path | None = None) -> list[BackupFile]:
    folder = folder or config.backup_dir()
    if not folder.exists():
        return []
    found = [b for p in folder.iterdir() if (b := _parse(p))]
    return sorted(found, key=lambda b: b.taken_at, reverse=True)


def _check(path: Path) -> None:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"{path.name} não é um banco válido: {exc}") from None
    finally:
        conn.close()
    if result != "ok":
        raise BackupError(f"{path.name} falhou na verificação de integridade: {result}")


def create(
    db_file: Path,
    *,
    reason: str | None = None,
    folder: Path | None = None,
    now: datetime | None = None,
) -> BackupFile:
    """Copia o banco para a pasta de backups e verifica a cópia."""
    if not db_file.exists():
        raise BackupError(f"banco não encontrado: {db_file}")
    folder = folder or config.backup_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    name = f"ft-{stamp}" + (f"-{reason}" if reason else "") + ".db"
    target = folder / name
    n = 2
    while target.exists():  # dois backups no mesmo segundo
        target = folder / name.replace(".db", f"-{n}.db")
        n += 1
    src = sqlite3.connect(db_file)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.chmod(target, 0o600)
    _check(target)
    parsed = _parse(target)
    if parsed is None:  # nome com sufixo "-2": ainda casa com o padrão
        raise BackupError(f"nome de backup inesperado: {target.name}")
    return parsed


def prune(
    folder: Path | None = None,
    *,
    daily: int | None = None,
    weekly: int | None = None,
    monthly: int | None = None,
) -> list[Path]:
    """Apaga o que a rotação não mantém. Devolve os arquivos removidos."""
    daily = int(config.get("backup.diarios")) if daily is None else daily
    weekly = int(config.get("backup.semanais")) if weekly is None else weekly
    monthly = int(config.get("backup.mensais")) if monthly is None else monthly
    backups = list_backups(folder)  # mais novo primeiro
    keep: set[Path] = {b.path for b in backups[:ALWAYS_KEEP]}
    for limit, bucket in (
        (daily, lambda d: d.strftime("%Y-%m-%d")),
        (weekly, lambda d: "{}-W{:02d}".format(*d.isocalendar()[:2])),
        (monthly, lambda d: d.strftime("%Y-%m")),
    ):
        seen: set[str] = set()
        for b in backups:
            key = bucket(b.taken_at)
            if key in seen:
                continue
            if len(seen) >= limit:
                break
            seen.add(key)
            keep.add(b.path)
    removed = []
    for b in backups:
        if b.path not in keep:
            b.path.unlink()
            removed.append(b.path)
    return removed


def auto(db_file: Path, *, now: datetime | None = None) -> BackupFile | None:
    """Backup diário: só se o último tiver mais de 24 h. Silencioso e tolerante a falhas
    de disco (um backup que falha não pode impedir o uso do app)."""
    if not config.get("backup.automatico") or not db_file.exists() or db_file.stat().st_size == 0:
        return None
    now = now or datetime.now()
    latest = next(iter(list_backups()), None)
    if latest and now - latest.taken_at < AUTO_INTERVAL:
        return None
    try:
        made = create(db_file, reason="auto", now=now)
        prune()
    except (OSError, sqlite3.Error, BackupError):
        return None
    return made


def before_migration(db_file: Path, from_version: int) -> BackupFile | None:
    """Backup obrigatório antes de aplicar migrações num banco existente."""
    if not db_file.exists() or db_file.stat().st_size == 0 or from_version == 0:
        return None
    return create(db_file, reason=f"antes-v{from_version}")


def restore(backup_file: Path, db_file: Path) -> BackupFile:
    """Restaura um backup sobre o banco atual. Antes, guarda o estado atual em backup."""
    if not backup_file.exists():
        raise BackupError(f"arquivo não encontrado: {backup_file}")
    _check(backup_file)
    safety = create(db_file, reason="antes-restauro") if db_file.exists() else None
    src = sqlite3.connect(f"file:{backup_file}?mode=ro", uri=True)
    dst = sqlite3.connect(db_file)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    os.chmod(db_file, 0o600)
    return safety  # type: ignore[return-value]


def open_db(db_file: Path) -> sqlite3.Connection:
    """Abre o banco do app: backup antes de migrar, migrações e backup diário."""
    from .db import connect, latest_version, schema_version

    version = schema_version(db_file)
    if 0 < version < latest_version():
        before_migration(db_file, version)
    conn = connect(db_file)
    auto(db_file)
    return conn
