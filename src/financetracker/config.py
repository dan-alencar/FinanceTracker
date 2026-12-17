"""Caminhos e configuração do app.

- Banco: `~/.local/share/financetracker/ft.db` (FT_DB sobrescreve, útil em testes).
- Configuração: `~/.config/financetracker/config.toml` (FT_CONFIG sobrescreve). Tudo é
  opcional: o que não estiver no arquivo usa o padrão de `DEFAULTS`.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from platformdirs import user_config_path, user_data_path

APP_NAME = "financetracker"


def data_dir() -> Path:
    return user_data_path(APP_NAME, appauthor=False)


def db_path() -> Path:
    override = os.environ.get("FT_DB")
    return Path(override).expanduser() if override else data_dir() / "ft.db"


def config_path() -> Path:
    override = os.environ.get("FT_CONFIG")
    if override:
        return Path(override).expanduser()
    return user_config_path(APP_NAME, appauthor=False) / "config.toml"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Setting:
    key: str  # "secao.chave"
    default: object
    help: str


SETTINGS: dict[str, Setting] = {
    s.key: s
    for s in (
        Setting("backup.automatico", True, "faz backup sozinho uma vez por dia e antes de migrar"),
        Setting("backup.pasta", "", "pasta dos backups (vazio = junto do banco, em backups/)"),
        Setting("backup.diarios", 7, "quantos backups diários manter"),
        Setting("backup.semanais", 4, "quantos backups semanais manter"),
        Setting("backup.mensais", 12, "quantos backups mensais manter"),
        Setting("tui.sync_horas", 6, "ao abrir a TUI, sincroniza se o último sync passou disso"),
        Setting("tui.animacao", True, "animação do anão"),
        Setting("projecao.dias", 90, "horizonte padrão da projeção"),
        Setting("projecao.variaveis", True, "estimar gastos variáveis (mediana dos últimos meses)"),
    )
}


def _read() -> dict:
    path = config_path()
    if not path.exists():
        return {}
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: TOML inválido ({exc})") from None


def _coerce(setting: Setting, value: object) -> object:
    kind = type(setting.default)
    if kind is bool:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("sim", "s", "true", "1", "on", "ligado"):
            return True
        if text in ("nao", "não", "n", "false", "0", "off", "desligado"):
            return False
        raise ConfigError(f"{setting.key} espera sim/não, recebeu {value!r}")
    if kind is int:
        try:
            number = int(value)  # type: ignore[call-overload]
        except (TypeError, ValueError):
            raise ConfigError(f"{setting.key} espera um número inteiro") from None
        if number < 0:
            raise ConfigError(f"{setting.key} não pode ser negativo")
        return number
    return str(value)


def get(key: str) -> object:
    setting = SETTINGS.get(key)
    if setting is None:
        raise ConfigError(f"configuração desconhecida: {key}")
    section, name = key.split(".")
    raw = _read().get(section, {}).get(name, setting.default)
    return _coerce(setting, raw)


def effective() -> dict[str, tuple[object, bool]]:
    """Valor efetivo de cada chave e se veio do arquivo (True) ou do padrão (False)."""
    data = _read()
    out = {}
    for key, setting in SETTINGS.items():
        section, name = key.split(".")
        in_file = name in data.get(section, {})
        out[key] = (_coerce(setting, data[section][name]) if in_file else setting.default, in_file)
    return out


def _toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def set_value(key: str, value: object) -> object:
    """Grava uma chave no arquivo (cria se preciso). Devolve o valor convertido."""
    setting = SETTINGS.get(key)
    if setting is None:
        raise ConfigError(f"configuração desconhecida: {key} (veja ft config)")
    coerced = _coerce(setting, value)
    data = _read()
    section, name = key.split(".")
    data.setdefault(section, {})[name] = coerced
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lines = ["# FinanceTracker: gerado por `ft config definir`; pode editar à mão.", ""]
    for sec in sorted(data):
        lines.append(f"[{sec}]")
        for k in sorted(data[sec]):
            lines.append(f"{k} = {_toml_value(data[sec][k])}")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return coerced


def backup_dir() -> Path:
    custom = str(get("backup.pasta")).strip()
    if custom:
        return Path(custom).expanduser()
    return db_path().parent / "backups"
