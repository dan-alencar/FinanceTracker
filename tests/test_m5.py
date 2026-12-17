"""M5: transferências, parcelas futuras/faturas previstas e recorrências."""

from __future__ import annotations

from datetime import date

import pytest
from typer.testing import CliRunner

from financetracker import installments, ledger, recurrences, transfers
from financetracker.cli import app
from financetracker.dates import add_months
from financetracker.reconcile import reconcile

TODAY = date(2026, 12, 17)


@pytest.fixture
def accounts(conn):
    chk = ledger.create_account(conn, "Nubank", "checking", opening_balance_cents=500000)
    card = ledger.create_account(conn, "Cartão", "credit_card", closing_day=3, due_day=10)
    inv = ledger.create_account(conn, "Tesouro", "investment")
    return chk, card, inv


def add(conn, account, when, cents, desc, **extra):
    tx = ledger.add_transaction(
        conn, account=account, when=when, amount_cents=cents, description=desc
    )
    if extra:
        cols = ", ".join(f"{k} = ?" for k in extra)
        conn.execute(f"UPDATE transactions SET {cols} WHERE id = ?", [*extra.values(), tx.id])
    return ledger.get_transaction(conn, tx.id)


def cat_name(conn, tx_id):
    return ledger.get_transaction(conn, tx_id).category_name


# --------------------------------------------------------------------------- datas


def test_add_months_clamps_day():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 12, 15), 2) == date(2027, 2, 15)
    assert add_months(date(2026, 3, 10), -3) == date(2025, 12, 10)
    assert add_months(date(2026, 2, 1), 0, day=31) == date(2026, 2, 28)


# --------------------------------------------------------------------------- transferências


def test_manual_transfer_and_bill_payment(conn, accounts):
    chk, card, inv = accounts
    out_tx, in_tx = transfers.transfer(
        conn, source=chk, target=inv, amount_cents=100000, when=TODAY
    )
    assert (out_tx.amount_cents, in_tx.amount_cents) == (-100000, 100000)
    assert out_tx.transfer_id == in_tx.transfer_id is not None
    assert out_tx.category_name == "Transferência entre contas"
    out_tx, in_tx = transfers.transfer(
        conn, source=chk, target=card, amount_cents=-5000, when=TODAY
    )
    assert in_tx.category_name == "Pagamento de fatura" and in_tx.description.startswith(
        "Pagamento"
    )
    with pytest.raises(transfers.TransferError):
        transfers.transfer(conn, source=chk, target=chk, amount_cents=1, when=TODAY)


def test_link_unlink_and_delete_releases_pair(conn, accounts):
    chk, card, _ = accounts
    a = add(conn, chk, TODAY, -30000, "Pagamento de fatura")
    b = add(conn, card, TODAY, 30000, "Pagamento recebido")
    with pytest.raises(transfers.TransferError, match="saída"):
        transfers.link(conn, a.id, add(conn, card, TODAY, -1, "x").id)
    transfers.link(conn, b.id, a.id)
    assert cat_name(conn, a.id) == cat_name(conn, b.id) == "Pagamento de fatura"
    with pytest.raises(transfers.TransferError, match="já está vinculado"):
        transfers.link(conn, a.id, b.id)
    assert transfers.unlink(conn, a.id) == 2
    assert ledger.get_transaction(conn, b.id).transfer_id is None
    transfers.link(conn, a.id, b.id)
    ledger.delete_transaction(conn, a.id)
    assert ledger.get_transaction(conn, b.id).transfer_id is None


def test_auto_link_rules(conn, accounts):
    chk, card, inv = accounts
    # par óbvio de pagamento de fatura (a ponta da corrente não tem categoria)
    p1 = add(conn, chk, date(2026, 12, 10), -45000, "Pagamento de fatura")
    p2 = add(conn, card, date(2026, 12, 10), 45000, "Pagamento recebido")
    # mesmo valor, contas diferentes, mas nada indica transferência: não vincula
    n1 = add(conn, chk, date(2026, 12, 5), -2000, "Padaria")
    n2 = add(conn, inv, date(2026, 12, 5), 2000, "Rendimento")
    # ambíguo: duas entradas possíveis para a mesma saída
    a1 = add(
        conn, chk, date(2026, 12, 1), -10000, "Transferência enviada", provider_category="04000000"
    )
    add(conn, inv, date(2026, 12, 1), 10000, "Aplicação")
    add(conn, card, date(2026, 12, 2), 10000, "Estorno")
    # distante demais no tempo
    add(conn, chk, date(2026, 11, 1), -7000, "Pagamento de fatura")
    add(conn, card, date(2026, 11, 9), 7000, "Pagamento recebido")
    # o usuário disse que é gasto: não mexe
    lazer = ledger.find_category(conn, "lazer")
    m1 = add(conn, chk, date(2026, 12, 12), -999, "Pagamento de fatura")
    ledger.update_transaction(conn, m1.id, category=lazer)
    add(conn, card, date(2026, 12, 12), 999, "Pagamento recebido")

    r = reconcile(conn, today=TODAY)
    assert (r.transfers, r.bill_payments, r.ambiguous_transfers) == (1, 1, 1)
    assert (
        ledger.get_transaction(conn, p1.id).transfer_id
        == ledger.get_transaction(conn, p2.id).transfer_id
    )
    assert ledger.get_transaction(conn, p1.id).category_source == "rule"
    for tx in (n1, n2, a1, m1):
        assert ledger.get_transaction(conn, tx.id).transfer_id is None
    assert cat_name(conn, m1.id) == "Lazer"
    assert reconcile(conn, today=TODAY).transfers == 0  # idempotente


# --------------------------------------------------------------------------- parcelas


def test_future_installments_and_bill_forecast(conn, accounts):
    _, card, _ = accounts
    for n in (1, 2):
        add(
            conn,
            card,
            add_months(date(2026, 11, 2), n - 1),
            -10000,
            f"Loja X {n}/4",
            installment_n=n,
            installment_total=4,
            purchase_date="2026-10-20",
        )
    add(
        conn,
        card,
        date(2026, 12, 12),
        -5000,
        "Loja Y - Parcela 3/3",
        installment_n=3,
        installment_total=3,
        purchase_date="2026-10-01",
    )  # terminou
    add(
        conn,
        card,
        date(2026, 6, 1),
        -800,
        "Antiga 1/5",
        installment_n=1,
        installment_total=5,
        purchase_date="2026-06-01",
    )  # parou de vir
    add(conn, card, date(2026, 12, 15), -1500, "Padaria", status="pending")

    fut = installments.future_installments(conn, today=TODAY)
    assert [(f.date, f.n, f.total, f.description) for f in fut] == [
        (date(2027, 1, 2), 3, 4, "Loja X"),
        (date(2027, 2, 2), 4, 4, "Loja X"),
    ]
    fc = installments.bill_forecasts(conn, today=TODAY)
    # pendente de 15/12 -> fecha 03/01, vence 10/01; parcela de 02/01 -> mesma fatura
    # parcela de 02/02 -> fatura de 10/02
    assert [(f.due_date, f.pending_cents, f.installments_cents) for f in fc] == [
        (date(2027, 1, 10), 1500, 10000),
        (date(2027, 2, 10), 0, 10000),
    ]


def test_bill_dates():
    assert installments.bill_dates(3, 10, date(2026, 12, 2)) == (
        date(2026, 12, 3),
        date(2026, 12, 10),
    )
    assert installments.bill_dates(3, 10, date(2026, 12, 3)) == (
        date(2027, 1, 3),
        date(2027, 1, 10),
    )
    # fecha 25, vence 5 do mês seguinte
    assert installments.bill_dates(25, 5, date(2026, 12, 20)) == (
        date(2026, 12, 25),
        date(2027, 1, 5),
    )


# --------------------------------------------------------------------------- recorrências


def _rec(conn, **kw):
    base = dict(description="Aluguel", amount_cents=-150000, day=5, start=date(2026, 9, 1))
    base.update(kw)
    return recurrences.create(conn, **base)


def test_occurrences():
    rec = recurrences.Recurrence(
        1, "x", -1, None, None, "monthly", 1, 31, None, date(2026, 1, 15), None, None, 15, True
    )
    assert recurrences.occurrences(rec, date(2026, 1, 1), date(2026, 4, 30)) == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
    ]
    weekly = recurrences.Recurrence(
        2, "x", -1, None, None, "weekly", 2, 0, None, date(2026, 12, 2), None, None, 15, True
    )  # quarta
    assert recurrences.occurrences(weekly, date(2026, 12, 1), date(2026, 12, 31)) == [
        date(2026, 12, 7),
        date(2026, 12, 21),
    ]
    yearly = recurrences.Recurrence(
        3,
        "IPVA",
        -1,
        None,
        None,
        "yearly",
        1,
        20,
        3,
        date(2026, 3, 1),
        date(2028, 12, 31),
        None,
        15,
        True,
    )
    assert recurrences.occurrences(yearly, date(2026, 1, 1), date(2030, 1, 1)) == [
        date(2026, 3, 20),
        date(2027, 3, 20),
        date(2028, 3, 20),
    ]


def test_match_status_and_overdue(conn, accounts):
    chk, _, _ = accounts
    moradia = ledger.find_category(conn, "moradia")
    rec = _rec(conn, account=chk, category=moradia, pattern="imobiliaria")
    t_sep = add(conn, chk, date(2026, 9, 6), -150000, "PIX Imobiliária Lar")
    t_oct = add(conn, chk, date(2026, 10, 4), -155000, "PIX Imobiliaria Lar")  # +3,3%
    add(conn, chk, date(2026, 10, 20), -150000, "PIX Imobiliaria Lar")  # segundo no mês: fora
    add(conn, chk, date(2026, 11, 5), -250000, "PIX Imobiliaria Lar")  # valor fora da tolerância
    add(conn, chk, date(2026, 11, 5), -150000, "Outra coisa")  # descrição não bate
    assert recurrences.match(conn, today=TODAY) == 2
    assert recurrences.match(conn, today=TODAY) == 0
    assert ledger.get_transaction(conn, t_sep.id).recurrence_id == rec.id
    assert cat_name(conn, t_oct.id) == "Moradia"
    st = recurrences.status(conn, rec, today=TODAY)
    assert st.last_paid == date(2026, 10, 4)
    # novembro e dezembro passaram da janela (8 dias) sem pagamento compatível
    assert st.overdue == [date(2026, 11, 5), date(2026, 12, 5)]
    assert st.next_due == date(2027, 1, 5)


def test_status_next_due(conn, accounts):
    chk, _, _ = accounts
    rec = _rec(conn, account=chk, day=20, start=date(2026, 12, 1))
    st = recurrences.status(conn, rec, today=TODAY)
    assert (st.overdue, st.next_due, st.last_paid) == ([], date(2026, 12, 20), None)
    add(conn, chk, date(2026, 12, 16), -150000, "Aluguel dezembro")
    recurrences.match(conn, today=TODAY)
    st = recurrences.status(conn, rec, today=TODAY)
    assert st.next_due == date(2027, 1, 20)  # dezembro já pago adiantado


def test_validation(conn):
    with pytest.raises(recurrences.RecurrenceError, match="semana"):
        _rec(conn, frequency="weekly", day=9)
    with pytest.raises(recurrences.RecurrenceError, match="dia do mês"):
        _rec(conn, day=40)
    with pytest.raises(recurrences.RecurrenceError, match="anterior"):
        _rec(conn, end=date(2026, 1, 1))


def test_suggest_and_accept(conn, accounts):
    chk, card, _ = accounts
    streaming = ledger.find_category(conn, "lazer")
    for m in range(7, 13):  # jul..dez, todo dia ~8
        t = add(conn, card, date(2026, m, 8), -5590, "Netflix.com")
        ledger.update_transaction(conn, t.id, category=streaming)
    for m in (7, 9, 11):  # com buracos: não sugere
        add(conn, chk, date(2026, m, 1), -3000, "Barbearia")
    for m in range(8, 13):  # valor variando demais: não sugere
        add(conn, chk, date(2026, m, 15), -1000 * m, "Mercado do bairro")
    for m in range(6, 10):  # parou em setembro: não sugere
        add(conn, chk, date(2026, m, 3), -2000, "Academia antiga")
    sugs = recurrences.suggest(conn, today=TODAY)
    assert [(s.pattern, s.months, s.day, s.amount_cents) for s in sugs] == [
        ("netflix.com", 6, 8, -5590)
    ]
    rec = recurrences.accept(conn, sugs[0], today=TODAY)
    assert rec.category_id == streaming.id and rec.account_id == card.id
    st = recurrences.status(conn, rec, today=TODAY)
    assert (st.overdue, st.last_paid, st.next_due) == ([], date(2026, 12, 8), date(2027, 1, 8))
    assert recurrences.suggest(conn, today=TODAY) == []


# --------------------------------------------------------------------------- CLI


def run(args):
    result = CliRunner().invoke(app, args)
    result.text = " ".join(result.output.split())
    return result


def test_cli_m5(db_file):
    assert run(["conta", "criar", "Nubank", "--tipo", "corrente", "--saldo", "1000"]).exit_code == 0
    assert run(["conta", "criar", "Cartão", "--tipo", "cartao"]).exit_code == 0
    r = run(["transferir", "200", "--de", "nubank", "--para", "cartao"])
    assert r.exit_code == 0 and "Pagamento de fatura" in r.text, r.text
    r = run(["ls"])
    assert "⇄" in r.text
    r = run(["desvincular", "1"])
    assert r.exit_code == 0 and "2 lançamento(s)" in r.text
    r = run(["vincular", "1", "2"])
    assert r.exit_code == 0
    r = run(["recorrente", "criar", "Aluguel", "1500", "--dia", "5", "-c", "moradia"])
    assert r.exit_code == 0 and "mensal, dia 5" in r.text, r.text
    r = run(["recorrente", "ls"])
    assert "Aluguel" in r.text and "-R$ 1.500,00" in r.text
    r = run(["recorrente", "criar", "X", "10", "--dia", "5", "-f", "diaria"])
    assert r.exit_code == 1 and "frequência" in r.text
    assert "nada novo" in run(["conciliar"]).text
    assert "nenhuma parcela" in run(["parcelas"]).text
    assert "nenhum padrão" in run(["recorrente", "sugerir"]).text
    assert run(["recorrente", "rm", "1"]).exit_code == 0


def _netflix_history(conn, card):
    for m in range(7, 13):
        add(conn, card, date(2026, m, 8), -5590, "Netflix.com")


def test_new_suggestions_announced_once_and_ignore(conn, accounts):
    _, card, _ = accounts
    _netflix_history(conn, card)
    fresh = recurrences.new_suggestions(conn, today=TODAY)
    assert [s.pattern for s in fresh] == ["netflix.com"]
    recurrences.mark_announced(conn, fresh)
    assert recurrences.new_suggestions(conn, today=TODAY) == []  # não repete
    assert len(recurrences.suggest(conn, today=TODAY)) == 1  # mas continua sugerida
    recurrences.ignore(conn, fresh)
    assert recurrences.suggest(conn, today=TODAY) == []
    assert recurrences.clear_ignored(conn) == 1
    assert len(recurrences.suggest(conn, today=TODAY)) == 1
    # um padrão diferente na mesma conta é novo
    for m in range(7, 13):
        add(conn, card, date(2026, m, 20), -2990, "Spotify")
    assert [s.pattern for s in recurrences.new_suggestions(conn, today=TODAY)] == ["spotify"]


def test_cli_announce_and_ignore(db_file):
    from financetracker import cli
    from financetracker.backup import open_db

    run(["conta", "criar", "Cartão", "--tipo", "cartao"])
    conn = open_db(db_file)
    card = ledger.find_account(conn, "cartao")
    today = date.today()
    for k in range(1, 7):  # últimos 6 meses, terminando no mês passado
        add(conn, card, add_months(today.replace(day=1), -k).replace(day=8), -5590, "Netflix.com")
    with cli.console.capture() as cap:
        cli._announce_new_recurrences(conn)
    assert "1 possível(is) recorrência(s) nova(s): Netflix.com" in cap.get()
    with cli.console.capture() as cap:
        cli._announce_new_recurrences(conn)
    assert cap.get() == ""  # só uma vez
    r = run(["recorrente", "sugerir", "--ignorar", "1"])
    assert r.exit_code == 0 and "ignorada" in r.text, r.text
    assert "nenhum padrão" in run(["recorrente", "sugerir"]).text
    r = run(["recorrente", "sugerir", "--reexibir"])
    assert "voltam a aparecer" in r.text and "Netflix.com" in r.text
    assert run(["recorrente", "sugerir", "--aceitar", "1", "--ignorar", "1"]).exit_code == 1
    r = run(["recorrente", "sugerir", "--aceitar", "1"])
    assert r.exit_code == 0 and "Netflix.com" in r.text
