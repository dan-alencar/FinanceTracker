"""Limite por ciclo da fatura: fatura sem recorrentes + recorrentes cíclicas + previsão."""

from datetime import date

import pytest

from financetracker import budget, ledger, recurrences, spending
from financetracker.db import connect

TODAY = date(2026, 12, 17)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "ft.db")
    yield c
    c.close()


@pytest.fixture
def accs(conn):
    chk = ledger.create_account(conn, "Nubank", "checking", opening_balance_cents=1_000_000)
    card = ledger.create_account(conn, "Cartão", "credit_card")
    conn.execute("UPDATE accounts SET closing_day = 3, due_day = 10 WHERE id = ?", (card.id,))
    ledger.set_default_account(conn, "nubank")
    budget.set_limit(conn, 500000)
    return chk, ledger.get_account(conn, card.id)


def add(conn, account, when, cents, desc, cat=None, **extra):
    category = ledger.find_category(conn, cat) if cat else None
    tx = ledger.add_transaction(
        conn, account=account, when=when, amount_cents=cents, description=desc, category=category
    )
    extra.setdefault("status", "pending" if account.kind == "credit_card" else "posted")
    cols = ", ".join(f"{k} = ?" for k in extra)
    conn.execute(f"UPDATE transactions SET {cols} WHERE id = ?", [*extra.values(), tx.id])
    return tx


def rec(conn, desc, cents, day, account, **kw):
    return recurrences.create(
        conn,
        description=desc,
        amount_cents=cents,
        day=day,
        start=date(2026, 6, 1),
        account=account,
        **kw,
    )


def test_cycle_follows_closing_day(conn, accs):
    assert spending.cycle(conn, TODAY)[:2] == (date(2026, 12, 3), date(2027, 1, 3))
    assert spending.cycle(conn, date(2027, 1, 3))[0] == date(2027, 1, 3)  # dia do fechamento
    assert spending.cycle(conn, date(2027, 1, 2))[1] == date(2027, 1, 3)
    conn.execute("UPDATE accounts SET closing_day = NULL")
    assert spending.cycle(conn, TODAY) == (date(2026, 12, 1), date(2027, 1, 1), None)


def test_limit_is_bill_without_recurring_plus_cyclic_recurrences(conn, accs):
    chk, card = accs
    netflix = rec(conn, "Netflix", -5590, 8, card)
    rec(conn, "Tim", -9698, 26, card)  # ainda não cobrada: entra pelo valor cadastrado
    unimed = rec(conn, "Unimed", -61588, 10, chk)
    rec(conn, "Psicóloga", -80000, 5, chk)  # pagou 600: conta 800 (valor do ciclo)
    rec(conn, "Salário", 500000, 5, chk)  # receita: fora
    recurrences.create(
        conn,
        description="Seguro anual",
        amount_cents=-90000,
        day=15,
        frequency="yearly",
        start=date(2026, 6, 15),
        account=chk,
    )  # fora do ciclo
    add(conn, card, date(2026, 12, 8), -5590, "Netflix", recurrence_id=netflix.id)
    add(conn, card, date(2026, 12, 9), -20000, "Mercado", "mercado")
    add(conn, card, date(2026, 12, 2), -3000, "Pendente empurrada", "lazer")  # vai p/ aberta
    add(conn, card, date(2026, 12, 12), 1000, "Estorno", "mercado")
    add(conn, card, date(2026, 12, 5), -12000, "TV 2/5", installment_n=2, installment_total=5)
    add(conn, chk, date(2026, 12, 7), -61588, "Unimed", recurrence_id=unimed.id)
    add(conn, chk, date(2026, 12, 7), -60000, "Pix psicóloga")
    add(conn, chk, date(2026, 12, 10), -9999, "Pix avulso")  # conta: fora
    add(conn, chk, date(2026, 12, 11), 25000, "Pix recebido")  # conta: fora
    lim = spending.compute(conn, TODAY)
    assert lim.bill_cents == 20000 + 3000 - 1000 + 12000  # sem a Netflix
    assert lim.recurring_card_cents == 5590 + 9698
    assert lim.recurring_direct_cents == 61588 + 80000
    # barra: fatura inteira (com recorrentes do cartão) + transferências ainda a pagar
    assert lim.card_bill_cents == lim.bill_cents + 5590 + 9698
    assert (lim.direct_paid_cents, lim.direct_open_cents) == (61588, 80000)  # Unimed paga
    assert lim.spent_cents == lim.card_bill_cents + 80000
    assert lim.recurring[0].description == "Psicóloga"


def test_recurrence_counts_once_whatever_the_day(conn, accs):
    chk, _ = accs
    rec(conn, "Psiquiatra", -45000, 3, chk)  # cai no dia do fechamento
    rec(conn, "Aluguel", -150000, 30, chk)
    lim = spending.compute(conn, TODAY)
    assert lim.recurring_direct_cents == 195000
    # e de novo, uma vez, no ciclo seguinte
    assert spending.compute(conn, date(2027, 1, 20)).recurring_direct_cents == 195000
    ended = rec(conn, "Curso", -30000, 10, chk, end=date(2026, 11, 30))
    assert ended.description not in [r.description for r in spending.compute(conn, TODAY).recurring]


def test_forecast_uses_cycle_rhythm(conn, accs):
    _, card = accs
    # 3 ciclos anteriores: alimentação 600/ciclo, 2/3 gastos depois do dia 15 do ciclo
    for start in (date(2026, 9, 3), date(2026, 10, 3), date(2026, 11, 3)):
        add(conn, card, start, -20000, "Mercado início", "alimentação", status="posted")
        add(
            conn, card, start.replace(day=25), -40000, "Mercado fim", "alimentação", status="posted"
        )
        add(conn, card, start.replace(day=5), -10000, "Cinema", "lazer", status="posted")
    add(conn, card, date(2026, 12, 4), -15000, "Mercado", "alimentação")
    fc = {f.name: f for f in spending.compute(conn, TODAY).forecast}
    food = fc["Alimentação"]
    assert (food.typical_cents, food.spent_cents) == (60000, 15000)
    assert food.remaining_cents == 40000  # o ritmo: só os 400 do fim do ciclo ainda faltam
    assert fc["Lazer"].remaining_cents == 0  # lazer costuma ser no começo do ciclo
    lim = spending.compute(conn, TODAY)
    assert lim.projected_cents == lim.spent_cents + 40000


def test_forecast_ignores_recurring_installments_and_account(conn, accs):
    chk, card = accs
    netflix = rec(conn, "Netflix", -5590, 8, card)
    for start in (date(2026, 9, 3), date(2026, 10, 3), date(2026, 11, 3)):
        add(
            conn,
            card,
            start.replace(day=20),
            -5590,
            "Netflix",
            recurrence_id=netflix.id,
            status="posted",
        )
        add(
            conn,
            card,
            start.replace(day=20),
            -9000,
            "Loja 1/3",
            installment_n=1,
            installment_total=3,
            status="posted",
        )
        add(conn, chk, start.replace(day=20), -7000, "Pix", "alimentação")
    assert spending.compute(conn, TODAY).forecast == []


def test_no_limit(conn, accs):
    budget.set_limit(conn, None)
    assert spending.compute(conn, TODAY) is None


def test_paid_status_and_manual_marks(conn, accs):
    chk, card = accs
    psiq = rec(conn, "Psiquiatra", -45000, 3, chk)
    unimed = rec(conn, "Unimed", -61588, 10, chk)
    tim = rec(conn, "Tim", -9698, 26, card)
    cabelo = rec(conn, "Cabelo", -11000, 10, chk)
    psico = rec(conn, "Psicóloga", -80000, 5, chk)
    add(conn, chk, date(2026, 11, 30), -45000, "Pix psiquiatra", recurrence_id=psiq.id)
    add(conn, card, date(2026, 11, 26), -9698, "Tim nov", recurrence_id=tim.id, status="posted")
    add(conn, chk, date(2026, 12, 7), -61588, "Pix Unimed", recurrence_id=unimed.id)
    add(conn, chk, date(2026, 12, 7), -60000, "Pix psicóloga", recurrence_id=psico.id)
    items = {r.description: r for r in spending.compute(conn, TODAY).recurring}
    assert items["Psiquiatra"].paid  # pago adiantado, perto do dia 3
    assert not items["Tim"].paid  # a de 26/11 é do ciclo anterior
    assert items["Psicóloga"].paid and items["Psicóloga"].cents == 60000  # vale o que saiu
    assert not items["Cabelo"].paid and items["Cabelo"].cents == 11000
    # correções à mão, só para este ciclo
    spending.mark(conn, [unimed.id], False, today=TODAY)
    spending.mark(conn, [cabelo.id], True, today=TODAY)
    lim = spending.compute(conn, TODAY)
    items = {r.description: r for r in lim.recurring}
    assert not items["Unimed"].paid and items["Unimed"].manual
    assert items["Cabelo"].paid and items["Cabelo"].cents == 11000  # sem lançamento: cadastrado
    assert lim.recurring_open_cents == 61588 + 9698
    nxt = {r.description: r for r in spending.compute(conn, date(2027, 1, 20)).recurring}
    assert not nxt["Cabelo"].manual  # o ciclo seguinte volta ao automático
    spending.mark(conn, [unimed.id], None, today=TODAY)
    assert {r.description: r for r in spending.compute(conn, TODAY).recurring}["Unimed"].paid
    with pytest.raises(recurrences.RecurrenceError):
        spending.mark(conn, [999], True, today=TODAY)


def test_cli_marcar(db_file):
    from typer.testing import CliRunner

    from financetracker.cli import app

    runner = CliRunner()
    runner.invoke(app, ["conta", "criar", "Nubank", "--tipo", "corrente"])
    runner.invoke(app, ["recorrente", "criar", "Cabelo", "110", "--dia", "10", "-a", "nubank"])
    runner.invoke(app, ["orcamento", "limite", "3000"])
    r = runner.invoke(app, ["recorrente", "marcar", "1"])
    assert r.exit_code == 0 and "paga no ciclo" in r.output
    r = runner.invoke(app, ["orcamento", "limite"])
    assert "✔ pago" in r.output and "(manual)" in r.output
