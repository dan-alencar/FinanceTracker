"""M6: resumo/orçamento, metas, investimentos e projeção de fluxo de caixa."""

from __future__ import annotations

from datetime import date

import pytest
from typer.testing import CliRunner

from financetracker import (
    budget,
    goals,
    installments,
    investments,
    ledger,
    projection,
    recurrences,
    transfers,
)
from financetracker.cli import app

TODAY = date(2026, 12, 17)


@pytest.fixture
def accs(conn):
    chk = ledger.create_account(conn, "Nubank", "checking", opening_balance_cents=300000)
    card = ledger.create_account(conn, "Cartão", "credit_card", closing_day=3, due_day=10)
    inv = ledger.create_account(conn, "Tesouro", "investment")
    return chk, card, inv


def add(conn, account, when, cents, desc, cat=None, **extra):
    category = ledger.find_category(conn, cat) if cat else None
    tx = ledger.add_transaction(
        conn, account=account, when=when, amount_cents=cents, description=desc, category=category
    )
    if extra:
        cols = ", ".join(f"{k} = ?" for k in extra)
        conn.execute(f"UPDATE transactions SET {cols} WHERE id = ?", [*extra.values(), tx.id])
    return tx


# --------------------------------------------------------------------------- resumo e orçamento


def test_parse_month():
    assert budget.parse_month(None, today=TODAY) == "2026-12"
    assert budget.parse_month("passado", today=TODAY) == "2026-11"
    assert budget.parse_month("3", today=TODAY) == "2026-03"
    assert budget.parse_month("02/27", today=TODAY) == "2027-02"
    assert budget.parse_month("2026-01", today=TODAY) == "2026-01"
    with pytest.raises(budget.BudgetError):
        budget.parse_month("13/2026", today=TODAY)


def test_summary_excludes_transfers_and_nets_refunds(conn, accs):
    chk, card, inv = accs
    add(conn, chk, date(2026, 12, 1), 500000, "Salário", "salário")
    add(conn, card, date(2026, 12, 2), -10000, "Restaurante", "alimentação")
    add(conn, card, date(2026, 12, 3), -5000, "iFood", "alimentação", status="pending")
    add(conn, card, date(2026, 12, 4), 2000, "Estorno restaurante", "alimentação")
    add(conn, chk, date(2026, 12, 5), -3000, "Coisa sem categoria")
    add(conn, chk, date(2026, 11, 30), -99999, "Mês passado", "lazer")
    transfers.transfer(conn, source=chk, target=card, amount_cents=10000, when=date(2026, 12, 10))
    transfers.transfer(conn, source=chk, target=inv, amount_cents=50000, when=date(2026, 12, 11))
    budget.set_budget(conn, ledger.find_category(conn, "alimentação"), 10000)
    budget.set_budget(conn, ledger.find_category(conn, "mercado"), 50000)
    s = budget.summary(conn, "2026-12")
    lines = {ln.name: ln for ln in s.lines}
    assert (s.income_cents, s.expense_cents, s.net_cents) == (500000, 16000, 484000)
    assert s.transfers_cents == 60000  # valor movido nos 2 pares
    assert lines["Alimentação"].total_cents == 13000 and lines["Alimentação"].count == 3
    assert lines["Alimentação"].used_pct == pytest.approx(130)
    assert lines["Mercado"].total_cents == 0 and lines["Mercado"].budget_cents == 50000
    assert lines["Sem categoria"].total_cents == 3000
    assert [ln.name for ln in s.over_budget] == ["Alimentação"]
    # limite específico do mês vence o padrão
    budget.set_budget(conn, ledger.find_category(conn, "alimentação"), 20000, "2026-12")
    assert budget.summary(conn, "2026-12").over_budget == []
    assert budget.summary(conn, "2027-01").lines[0].budget_cents == 10000
    with pytest.raises(budget.BudgetError, match="despesa"):
        budget.set_budget(conn, ledger.find_category(conn, "salário"), 100)
    assert [m.month for m in budget.history(conn, 3, today=TODAY)] == [
        "2026-10",
        "2026-11",
        "2026-12",
    ]


# --------------------------------------------------------------------------- metas


def test_goals_manual_and_account(conn, accs):
    chk, _, inv = accs
    viagem = goals.create(conn, "Viagem", 600000, deadline=date(2027, 6, 30))
    goals.contribute(conn, viagem, 100000, TODAY)
    pr = goals.progress(conn, viagem, today=TODAY)
    assert (pr.saved_cents, round(pr.pct), pr.months_left) == (100000, 17, 6)
    assert pr.monthly_needed_cents == 83334  # 5000,00 / 6, para cima
    reserva = goals.create(conn, "Reserva de emergência", 100000, account=inv)
    transfers.transfer(conn, source=chk, target=inv, amount_cents=120000, when=TODAY)
    pr = goals.progress(conn, reserva, today=TODAY)
    assert pr.done and pr.pct == 100 and pr.monthly_needed_cents is None
    with pytest.raises(goals.GoalError, match="saldo de uma conta"):
        goals.contribute(conn, reserva, 1, TODAY)
    with pytest.raises(goals.GoalError, match="já existe"):
        goals.create(conn, "viagem", 1)
    assert goals.find(conn, "res").id == reserva.id
    goals.delete(conn, viagem)
    assert [g.name for g in goals.list_all(conn)] == ["Reserva de emergência"]


# --------------------------------------------------------------------------- investimentos


def test_investment_value_updates(conn, accs):
    chk, _, inv = accs
    transfers.transfer(conn, source=chk, target=inv, amount_cents=100000, when=date(2026, 11, 1))
    tx = investments.update_value(conn, inv, 101500, date(2026, 12, 1))
    assert (tx.amount_cents, tx.category_name) == (1500, "Rendimentos")
    assert investments.update_value(conn, inv, 101500, date(2026, 12, 2)) is None
    tx = investments.update_value(conn, inv, 101000, TODAY)
    assert tx.amount_cents == -500 and tx.description == "Desvalorização"
    (st,) = investments.status(conn, today=TODAY)
    assert (st.balance_cents, st.contributed_cents, st.yield_cents) == (101000, 100000, 1000)
    assert st.yield_pct == pytest.approx(1.0) and st.last_update == TODAY
    with pytest.raises(investments.InvestmentError):
        investments.update_value(conn, chk, 1, TODAY)
    # rendimento é receita, mas aportes (transferências) não
    s = budget.summary(conn, "2026-12")
    assert s.income_cents == 1000 and s.expense_cents == 0


# --------------------------------------------------------------------------- projeção


def test_projection(conn, accs):
    chk, card, inv = accs
    ledger.set_default_account(conn, "nubank")
    recurrences.create(
        conn,
        description="Salário",
        amount_cents=500000,
        day=5,
        start=date(2026, 12, 1),
        account=chk,
    )
    add(conn, chk, date(2026, 12, 5), 500000, "Salário")  # dezembro já caiu
    recurrences.create(
        conn, description="Aluguel", amount_cents=-150000, day=20, start=date(2026, 12, 1)
    )
    recurrences.create(
        conn,
        description="Internet",
        amount_cents=-10000,
        day=1,
        start=date(2026, 12, 1),
        account=chk,
    )  # dezembro não pago: atrasada
    recurrences.create(
        conn,
        description="Streaming",
        amount_cents=-4000,
        day=15,
        start=date(2026, 12, 1),
        account=card,
    )  # vai para a fatura
    recurrences.create(
        conn, description="Aporte", amount_cents=-1000, day=1, start=date(2026, 12, 1), account=inv
    )  # fora do disponível
    # fatura fechada a pagar em 10/01? não: fechada em 03/12, vence 10/12 (passou). Aberta:
    add(conn, card, date(2026, 12, 12), -20000, "Compra pendente", status="pending")
    add(
        conn,
        card,
        date(2026, 11, 20),
        -30000,
        "TV 1/3",
        installment_n=1,
        installment_total=3,
        purchase_date="2026-11-20",
    )
    conn.execute(
        "INSERT INTO card_bills (account_id, external_id, closing_date, due_date, total_cents, "
        "minimum_cents, charges_cents, paid_cents) VALUES (?, 'b', '2026-12-15', '2026-12-22', "
        "70000, 0, 0, 20000)",
        (card.id,),
    )
    recurrences.match(conn, today=TODAY)  # no uso real roda após sync/importação
    p = projection.project(conn, days=45, today=TODAY)
    ev = [(e.date, e.amount_cents, e.description) for e in p.events]
    assert p.opening_cents == 800000  # saldo inicial + salário de dezembro
    assert ev == [
        (date(2026, 12, 17), -10000, "Internet (atrasada desde 01/12)"),
        (date(2026, 12, 20), -150000, "Aluguel"),
        (date(2026, 12, 22), -50000, "Fatura Cartão"),
        (date(2027, 1, 1), -10000, "Internet"),
        (date(2027, 1, 5), 500000, "Salário"),
        # aberta: pendente 200 + parcela 2/3 (20/12 -> fecha 03/01) 300; o streaming de
        # 15/01 fecha em 03/02 e vence 10/02, fora do horizonte de 45 dias
        (date(2027, 1, 10), -50000, "Fatura Cartão"),
        (date(2027, 1, 20), -150000, "Aluguel"),
    ]
    assert p.lowest == (date(2027, 1, 1), 800000 - 10000 - 150000 - 50000 - 10000)
    assert p.first_negative is None
    assert p.closing_cents == 800000 - 10000 - 150000 - 50000 - 10000 + 500000 - 50000 - 150000


def test_projection_prepaid_credit_carries_over(conn, accs):
    _chk, card, _ = accs
    ledger.set_default_account(conn, "nubank")
    add(conn, card, date(2026, 12, 12), -20000, "Compra", status="pending")
    add(conn, card, date(2026, 12, 13), 25000, "Pagamento recebido", status="pending")
    add(
        conn,
        card,
        date(2026, 12, 5),
        -10000,
        "Loja 1/2",
        installment_n=1,
        installment_total=2,
        purchase_date="2026-12-05",
    )
    p = projection.project(conn, days=90, today=TODAY)
    # aberta (10/01): 200 + parcela 1/2 de 05/12 (já efetivada, depois do fechamento de 03/12)
    # 100 - 250 de pagamento = 50; parcela 2/2 (05/01 -> vence 10/02): 100
    assert [(e.date, e.amount_cents) for e in p.events if e.kind == "fatura"] == [
        (date(2027, 1, 10), -5000),
        (date(2027, 2, 10), -10000),
    ]
    # sem a parcela no período aberto, o crédito de 50 passa para a fatura seguinte
    conn.execute("UPDATE transactions SET date = '2026-12-01' WHERE description = 'Loja 1/2'")
    p = projection.project(conn, days=90, today=TODAY)
    assert [(e.date, e.amount_cents) for e in p.events if e.kind == "fatura"] == [
        (date(2027, 1, 10), -5000)
    ]


def test_projection_manual_card_uses_balance(conn, accs):
    _chk, card, _ = accs
    ledger.set_default_account(conn, "nubank")
    add(conn, card, date(2026, 12, 1), -12345, "Compra no cartão manual")
    p = projection.project(conn, days=30, today=TODAY)
    assert [(e.date, e.amount_cents) for e in p.events] == [(date(2027, 1, 10), -12345)]


def test_sparkline():
    assert projection.sparkline([0, 50, 100]) == "▁▄█"
    assert projection.sparkline([5, 5]) == "▄▄"
    assert len(projection.sparkline(list(range(200)), width=50)) == 50
    assert len(projection.sparkline(list(range(91)), width=60)) == 60  # 90 dias em 60 colunas


# --------------------------------------------------------------------------- CLI


def run(args):
    result = CliRunner().invoke(app, args)
    result.text = " ".join(result.output.split())
    return result


def test_cli_m6(db_file):
    run(["conta", "criar", "Nubank", "--tipo", "corrente", "--saldo", "1000"])
    run(["conta", "criar", "Tesouro", "--tipo", "investimento"])
    run(["add", "300", "mercado", "-c", "mercado"])
    r = run(["orcamento", "definir", "mercado", "250"])
    assert r.exit_code == 0 and "todo mês" in r.text
    r = run(["orcamento"])
    assert "Mercado" in r.text and "120%" in r.text, r.text
    r = run(["resumo"])
    assert "Mercado" in r.text and "estourou" in r.text
    assert "receitas" in run(["resumo", "--meses", "3"]).text
    r = run(["meta", "criar", "Viagem", "5000", "--prazo", "12/2030"])
    assert r.exit_code == 0
    assert "Viagem" in run(["meta", "aportar", "viag", "1000"]).text
    r = run(["meta", "ls"])
    assert "20%" in r.text and "31/12/2030" in r.text
    r = run(["transferir", "500", "--de", "nubank", "--para", "tesouro"])
    assert r.exit_code == 0
    r = run(["investimento", "atualizar", "tesouro", "510"])
    assert "Rendimento" in r.text and "+R$ 10,00" in r.text, r.text
    assert "+2.0%" in run(["investimento", "ls"]).text
    r = run(["projecao", "--dias", "30"])
    assert r.exit_code == 0 and "disponível hoje" in r.text and "sem eventos" in r.text
    assert run(["orcamento", "rm", "mercado"]).exit_code == 0
    assert run(["orcamento", "definir", "salário", "10"]).exit_code == 1


def test_pending_payment_of_closed_bill_is_not_credit(conn, accs):
    """Caso real do Nubank: a fatura fechou em 03/12, foi paga em 06/12 e o 'Pagamento
    recebido' ainda aparece pendente no cartão. Não pode virar crédito na fatura aberta."""
    chk, card, _ = accs
    ledger.set_default_account(conn, "nubank")
    conn.execute(
        "INSERT INTO card_bills (account_id, external_id, closing_date, due_date, total_cents, "
        "minimum_cents, charges_cents, paid_cents) VALUES (?, 'b', '2026-12-03', '2026-12-10', "
        "80000, 0, 0, 80000)",
        (card.id,),
    )
    pay_out = add(conn, chk, date(2026, 12, 6), -80000, "Pagamento de fatura")
    pay_in = add(conn, card, date(2026, 12, 6), 80000, "Pagamento recebido", status="pending")
    transfers.link(conn, pay_out.id, pay_in.id)
    add(conn, card, date(2026, 12, 12), -20000, "Compra", status="pending")
    p = projection.project(conn, days=40, today=TODAY)
    assert [(e.date, e.amount_cents) for e in p.events if e.kind == "fatura"] == [
        (date(2027, 1, 10), -20000)
    ]


# --------------------------------------------------------------------------- variáveis e fatura


def test_variable_monthly_median_and_exclusions(conn, accs):
    chk, card, inv = accs
    # set, out, nov: 1000, 3000 (viagem), 1200 -> mediana 1200
    for month, cents in ((9, 100000), (10, 300000), (11, 120000)):
        add(conn, card, date(2026, month, 10), -cents, "Mercado", "mercado")
    # não contam: parcela, recorrência, transferência, receita, mês corrente
    add(conn, card, date(2026, 11, 2), -99999, "TV 1/10", installment_n=1, installment_total=10)
    rec = recurrences.create(
        conn, description="Netflix", amount_cents=-5590, day=8, start=date(2026, 9, 1), account=card
    )
    add(conn, card, date(2026, 11, 8), -5590, "Netflix", recurrence_id=rec.id)
    transfers.transfer(conn, source=chk, target=card, amount_cents=50000, when=date(2026, 11, 10))
    add(conn, card, date(2026, 12, 1), -77777, "Mês corrente", "lazer")
    # estorno abate na categoria; sem categoria conta só se for saída
    add(conn, card, date(2026, 11, 20), 20000, "Estorno mercado", "mercado")
    add(conn, card, date(2026, 11, 21), -1000, "Sem categoria")
    add(conn, card, date(2026, 11, 22), 5000, "Crédito sem categoria")
    assert projection.variable_monthly(conn, card.id, today=TODAY) == 101000  # nov: 1200-200+10
    assert projection.variable_monthly(conn, inv.id, today=TODAY) == 0


def _outlook_fixture(conn, accs):
    chk, card, _ = accs
    ledger.set_default_account(conn, "nubank")
    for month in (9, 10, 11):  # cartão: 900/mês variável; corrente: 304,40/mês
        add(conn, card, date(2026, month, 15), -90000, "Mercado", "mercado")
        add(conn, chk, date(2026, month, 15), -30440, "Padaria", "alimentação")
    add(conn, card, date(2026, 12, 10), -40000, "Compra da fatura aberta", status="pending")
    recurrences.create(
        conn,
        description="Salário",
        amount_cents=500000,
        day=5,
        start=date(2026, 12, 1),
        account=chk,
    )
    add(conn, chk, date(2026, 12, 5), 500000, "Salário")
    recurrences.create(
        conn,
        description="Aluguel",
        amount_cents=-150000,
        day=20,
        start=date(2026, 12, 1),
        account=chk,
    )
    recurrences.match(conn, today=TODAY)
    return chk, card


def test_projection_includes_variable_spending(conn, accs):
    _, card = _outlook_fixture(conn, accs)
    certain = projection.project(conn, days=30, today=TODAY, include_variable=False)
    est = projection.project(conn, days=30, today=TODAY, include_variable=True)
    assert est.variable_daily_cents == 1000  # 304,40 / 30,44
    assert est.card_variable_monthly[card.id] == 90000
    bill_certain = next(e for e in certain.events if e.kind == "fatura")
    bill_est = next(e for e in est.events if e.kind == "fatura")
    # fatura de 10/01: fecha em 03/01; estima de amanhã (18/12) a 02/01 = 16 dias, porque
    # as compras de hoje já estão na fatura (sem contagem dupla)
    assert bill_certain.amount_cents == -40000 and bill_certain.estimated_cents == 0
    assert bill_est.estimated_cents == 16 * round(90000 / 30.44)
    assert bill_est.amount_cents == -(40000 + bill_est.estimated_cents)
    # o saldo desce 10,00 por dia a partir de amanhã
    assert est.balances[1][1] == certain.balances[1][1] - 1000
    diff = certain.closing_cents - est.closing_cents
    assert diff == 30 * 1000 + bill_est.estimated_cents
    # conta e cartão começam a estimar no mesmo dia (amanhã)
    assert est.balances[0][1] == certain.balances[0][1]


def test_bill_outlook(conn, accs):
    _chk, card = _outlook_fixture(conn, accs)
    o = projection.bill_outlook(conn, card, today=TODAY, include_variable=False)
    assert (o.closing, o.due) == (date(2027, 1, 3), date(2027, 1, 10))
    assert (o.current_cents, o.estimated_cents, o.total_cents) == (40000, 0, 40000)
    # disponível: 3000 inicial + 5000 salário - 304,40*3 padarias
    assert o.opening_cents == 300000 + 500000 - 3 * 30440
    assert o.incomes_cents == 500000  # salário de 05/01
    assert o.fixed_cents == 150000  # aluguel de 20/12 (o de 20/01 é depois do vencimento)
    assert o.before_cents == o.opening_cents + 500000 - 150000
    assert o.after_cents == o.before_cents - 40000
    est = projection.bill_outlook(conn, card, today=TODAY, include_variable=True)
    assert est.estimated_cents > 0 and est.variable_cents == 1000 * 24
    assert est.after_cents == o.after_cents - est.estimated_cents - est.variable_cents
    no_days = ledger.create_account(conn, "Outro cartão", "credit_card")
    assert projection.bill_outlook(conn, no_days, today=TODAY) is None


def test_cli_fatura(db_file):
    run(["conta", "criar", "Nubank", "--tipo", "corrente", "--saldo", "1000"])
    run(["conta", "criar", "Cartão", "--tipo", "cartao"])
    assert "defina o fechamento" in run(["fatura"]).text
    from financetracker.backup import open_db

    conn = open_db(db_file)
    conn.execute("UPDATE accounts SET closing_day = 3, due_day = 10 WHERE kind = 'credit_card'")
    card = ledger.find_account(conn, "cartao")
    add(conn, card, date.today(), -150000, "Compra grande", status="pending")
    r = run(["fatura"])
    assert r.exit_code == 0, r.text
    assert "fatura hoje R$ 1.500,00" in r.text and "saldo depois de pagar -R$ 500,00" in r.text
    assert "faltam R$ 500,00" in r.text and "cadastre o salário" in r.text
    r = run(["projecao", "--sem-variaveis", "--dias", "45"])
    assert r.exit_code == 0 and "Fatura Cartão" in r.text


def test_monthly_limit_and_card_overview(conn, accs):
    _, card = _outlook_fixture(conn, accs)
    assert budget.monthly_limit(conn) is None
    with pytest.raises(budget.BudgetError):
        budget.set_limit(conn, 0)
    budget.set_limit(conn, 100000)
    lim = budget.monthly_limit(conn, TODAY)
    assert (lim.start, lim.end, lim.card_name) == (date(2026, 12, 3), date(2027, 1, 3), card.name)
    assert lim.card_cents == 40000  # só a compra aberta no cartão; salário e padarias fora
    assert lim.recurring_reserved_cents == 150000  # aluguel de 20/12, a vencer no ciclo
    assert lim.remaining_cents == 100000 - lim.spent_cents
    budget.set_limit(conn, None)
    assert budget.get_limit(conn) is None

    add(conn, card, date(2026, 12, 2), -60000, "TV 1/3", installment_n=1, installment_total=3)
    o = projection.card_overview(conn, card, today=TODAY)
    assert o.current_due == date(2027, 1, 10)
    # 1/3 (02/12) caiu na fatura fechada em 03/12; 2/3 (02/01) na atual; 3/3 (02/02) na próxima
    assert o.current_cents == 40000 + 60000
    assert o.future_cents == 60000
    assert o.closed_cents == 0


def test_cli_limite(db_file):
    run(["conta", "criar", "Nubank", "--tipo", "corrente"])
    assert "sem limite" in run(["orcamento", "limite"]).text
    r = run(["orcamento", "limite", "3000"])
    assert r.exit_code == 0 and "R$ 3.000,00" in r.text and "resta" in r.text
    assert "removido" in run(["orcamento", "limite", "--remover"]).text


def test_open_bill_counts_posted_purchases(conn, accs):
    _chk, card, _ = accs
    ledger.set_default_account(conn, "nubank")
    add(conn, card, date(2026, 12, 15), -3000, "Pendente", status="pending")
    add(conn, card, date(2026, 12, 10), -7000, "Manual efetivada")  # período aberto
    add(conn, card, date(2026, 11, 20), -9999, "Fatura anterior")  # fora do período
    transfers.transfer(conn, source=_chk, target=card, amount_cents=50000, when=date(2026, 12, 10))
    f = next(f for f in installments.bill_forecasts(conn, today=TODAY) if f.account_id == card.id)
    assert (f.due_date, f.pending_cents, f.posted_cents, f.total_cents) == (
        date(2027, 1, 10),
        3000,
        7000,
        10000,
    )
    # o banco já informou essa fatura: vale o valor dele, sem somar as efetivadas de novo
    conn.execute(
        "INSERT INTO card_bills (account_id, external_id, due_date, closing_date, total_cents, "
        "paid_cents) VALUES (?, 'x', '2027-01-10', '2027-01-03', 10000, 0)",
        (card.id,),
    )
    f = next(f for f in installments.bill_forecasts(conn, today=TODAY) if f.account_id == card.id)
    assert f.posted_cents == 0


def test_limit_follows_bill_cycle(conn, accs):
    chk, card, _ = accs
    ledger.set_default_account(conn, "nubank")
    conn.execute("UPDATE accounts SET closing_day = 3, due_day = 10 WHERE id = ?", (card.id,))
    budget.set_limit(conn, 50000)
    add(conn, card, date(2026, 12, 3), -20000, "Dia do fechamento", "lazer", status="pending")
    add(conn, card, date(2026, 12, 4), 3000, "Estorno", "lazer", status="pending")
    add(conn, chk, date(2026, 12, 6), -5000, "Pix avulso", "alimentação")  # conta: fora
    lim = budget.monthly_limit(conn, TODAY)
    assert (lim.start, lim.last_day) == (date(2026, 12, 3), date(2027, 1, 2))
    # a parte do cartão é exatamente a fatura atual
    assert lim.card_cents == projection.card_overview(conn, card, today=TODAY).current_cents
    assert (lim.card_cents, lim.spent_cents) == (17000, 17000)
    # no dia do fechamento já começa o ciclo seguinte
    assert budget.monthly_limit(conn, date(2027, 1, 3)).start == date(2027, 1, 3)
    # sem cartão com fechamento: mês do calendário
    conn.execute("UPDATE accounts SET closing_day = NULL WHERE id = ?", (card.id,))
    cal = budget.monthly_limit(conn, TODAY)
    assert (cal.start, cal.end, cal.card_name) == (date(2026, 12, 1), date(2027, 1, 1), None)


def test_limit_reserves_recurrences(conn, accs):
    chk, card, _ = accs
    conn.execute("UPDATE accounts SET closing_day = 3, due_day = 10 WHERE id = ?", (card.id,))
    budget.set_limit(conn, 500000)
    start = date(2026, 11, 1)
    aluguel = recurrences.create(
        conn, description="Aluguel", amount_cents=-150000, day=5, start=start, account=chk
    )  # 05/12: já pago
    recurrences.create(
        conn, description="Condomínio", amount_cents=-40000, day=28, start=start, account=chk
    )  # 28/12: ainda vai vencer -> reservado
    netflix = recurrences.create(
        conn, description="Netflix", amount_cents=-5590, day=8, start=start, account=card
    )  # no cartão, já cobrado
    recurrences.create(
        conn, description="Internet", amount_cents=-9990, day=20, start=start, account=card
    )  # no cartão, a vencer -> reservado
    recurrences.create(
        conn, description="Salário", amount_cents=500000, day=5, start=start, account=chk
    )  # receita: ignorada
    recurrences.create(
        conn,
        description="Seguro",
        amount_cents=-80000,
        day=15,
        frequency="yearly",
        start=date(2026, 6, 15),
        account=chk,
    )  # anual em junho: fora do ciclo
    add(conn, chk, date(2026, 12, 5), -152000, "Aluguel dez", recurrence_id=aluguel.id)
    add(conn, card, date(2026, 12, 8), -5590, "Netflix", recurrence_id=netflix.id, status="pending")
    add(conn, card, date(2026, 12, 9), -10000, "Mercado", "mercado", status="pending")
    add(conn, chk, date(2026, 12, 10), -7000, "Pix avulso")  # fora
    lim = budget.monthly_limit(conn, TODAY)
    # fatura: Netflix (uma vez só) + mercado + internet a vencer no cartão
    assert lim.card_cents == 5590 + 10000 + 9990
    assert lim.recurring_paid_cents == 152000  # valor real pago, não o previsto
    assert lim.recurring_reserved_cents == 40000  # condomínio, fora do cartão
    assert lim.spent_cents == 5590 + 10000 + 9990 + 152000 + 40000
    # pagamento poucos dias antes do ciclo vale para a ocorrência do ciclo
    conn.execute(
        "UPDATE transactions SET date = '2026-11-30' WHERE recurrence_id = ?", (aluguel.id,)
    )
    assert budget.monthly_limit(conn, TODAY).recurring_paid_cents == 152000


def test_update_recurrence_relinks(conn, accs):
    chk, card, _ = accs
    rec = recurrences.create(
        conn,
        description="Unimed",
        amount_cents=-50000,
        day=10,
        start=date(2026, 11, 1),
        account=chk,
    )
    add(conn, chk, date(2026, 12, 7), -61588, "Transferência enviada pelo Pix|UNIMED FORTALEZA")
    recurrences.match(conn, today=TODAY)
    assert recurrences.status(conn, rec, today=TODAY).last_paid is None  # 23% acima do valor
    rec = recurrences.update(conn, rec.id, amount_cents=-61588)
    assert rec.pattern == "unimed"
    assert recurrences.status(conn, rec, today=TODAY).last_paid == date(2026, 12, 7)
    # trocar a conta desfaz a ligação que não serve mais
    rec = recurrences.update(conn, rec.id, account=card)
    assert recurrences.status(conn, rec, today=TODAY).last_paid is None
    with pytest.raises(recurrences.RecurrenceError):
        recurrences.update(conn, rec.id, pattern="  ")
