import pytest

from financetracker.db import connect


@pytest.fixture
def conn():
    c = connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    path = tmp_path / "ft.db"
    monkeypatch.setenv("FT_DB", str(path))
    return path


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Nunca ler a configuração real do usuário nos testes."""
    monkeypatch.setenv("FT_CONFIG", str(tmp_path / "config.toml"))
