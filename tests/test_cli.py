from datetime import date

import pytest
from typer.testing import CliRunner

from financetracker.cli import app

runner = CliRunner()


def ft(*args, input=None):
    result = runner.invoke(app, list(args), input=input)
    return result


@pytest.fixture
def setup(db_file):
    assert ft("conta", "criar", "Nubank", "--saldo", "100").exit_code == 0
    assert (
        ft(
            "conta", "criar", "Cartão BB", "-t", "cartao", "--fechamento", "3", "--vencimento", "10"
        ).exit_code
        == 0
    )


def test_init(db_file):
    r = ft("init")
    assert r.exit_code == 0
    assert db_file.exists()


def test_add_expense_and_income(setup):
    r = ft("add", "35,90", "almoço", "no", "bandejão", "-c", "alim")
    assert r.exit_code == 0, r.output
    assert (
        "-R$ 35,90" in r.output and "almoço no bandejão" in r.output and "Alimentação" in r.output
    )
    # categoria de receita => entrada, mesmo sem sinal
    r = ft("add", "3500", "salário", "-c", "salario")
    assert "+R$ 3.500,00" in r.output
    # '+' explícito => entrada
    r = ft("add", "+20", "pix", "do", "joão")
    assert "+R$ 20,00" in r.output
    r = ft("saldo")
    assert "R$ 3.584,10" in r.output  # 100 - 35,90 + 3500 + 20


def test_add_to_other_account_with_date(setup):
    r = ft("add", "89,90", "tênis", "-a", "cartao", "-d", "01/12/2026")
    assert r.exit_code == 0, r.output
    assert "01/12/2026" in r.output and "Cartão BB" in r.output


def test_errors_exit_nonzero(setup):
    for args in (
        ["add", "abc", "x"],
        ["add", "10", "x", "-c", "xyz"],
        ["add", "10", "x", "-d", "32/13"],
        ["editar", "999", "-v", "1"],
        ["rm", "999", "-y"],
    ):
        r = ft(*args)
        assert r.exit_code == 1, args
        assert "✘" in r.output


def test_ls_edit_rm(setup):
    ft("add", "10", "café")
    r = ft("ls")
    assert "café" in r.output and "1 lançamento(s)" in r.output
    r = ft("editar", "1", "-v", "12,50", "-t", "café da manhã")
    assert "-R$ 12,50" in r.output and "café da manhã" in r.output  # mantém o sinal de saída
    r = ft("rm", "1", input="n\n")
    assert r.exit_code == 1
    r = ft("rm", "1", input="s\n")
    assert r.exit_code == 0 and "apagado" in r.output
    assert "nenhum lançamento" in ft("ls").output


def test_no_args_shows_balance(setup):
    r = ft()
    assert r.exit_code == 0
    assert "Patrimônio" in r.output


def test_default_account_required(db_file):
    r = ft("add", "10", "x")
    assert r.exit_code == 1 and "nenhuma conta padrão" in r.output


def test_ls_period_filter(setup):
    today = date.today().strftime("%d/%m/%Y")
    ft("add", "10", "antigo", "-d", "01/01/2020")
    ft("add", "20", "recente")
    r = ft("ls", "--de", today)
    assert "recente" in r.output and "antigo" not in r.output
