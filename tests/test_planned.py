"""Gastos/entradas planejados: projeção, reconhecimento automático, desfazer."""

from datetime import date

import pytest
from typer.testing import CliRunner

from financetracker import budget, ledger, planned, projection, spending
from financetracker.db import connect
from financetracker.reconcile import reconcile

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
    return chk, ledger.get_account(conn, card.id)


def add(conn, account, when, cents, desc, **extra):
    tx = ledger.add_transaction(
        conn, account=account, when=when, amount_cents=cents, description=desc
    )
    if extra:
        cols = ", ".join(f"{k} = ?" for k in extra)
        conn.execute(f"UPDATE transactions SET {cols} WHERE id = ?", [*extra.values(), tx.id])
    return tx


def test_create_validates(conn, accs):
    with pytest.raises(planned.PlannedError):
        planned.create(conn, description=" ", amount_cents=-100, due=TODAY)
    with pytest.raises(planned.PlannedError):
        planned.create(conn, description="X", amount_cents=0, due=TODAY)
    p = planned.create(
        conn, description="IPVA", amount_cents=-120000, due=date(2027, 1, 15), pattern="Detran CE"
    )
    assert p.pattern == "detran ce" and not p.done


def test_projection_includes_pending_planned(conn, accs):
    _, card = accs
    planned.create(conn, description="IPVA", amount_cents=-120000, due=date(2027, 1, 15))
    planned.create(conn, description="Reembolso", amount_cents=30000, due=date(2026, 12, 10))
    planned.create(
        conn, description="Passagem", amount_cents=-80000, due=date(2026, 12, 20), account=card
    )
    planned.create(conn, description="Longe", amount_cents=-5000, due=date(2027, 6, 1))
    p = projection.project(conn, days=30, today=TODAY, include_variable=False)
    ev = {(e.date, e.amount_cents, e.kind) for e in p.events}
    assert (date(2027, 1, 15), -120000, "planejado") in ev
    assert (TODAY, 30000, "planejado") in ev  # atrasado: cai hoje
    assert not any(e.description == "Longe" for e in p.events)
    # no cartão: entra na fatura de 10/01
    bill = next(e for e in p.events if e.kind == "fatura")
    assert (bill.date, bill.amount_cents) == (date(2027, 1, 10), -80000)


def test_match_links_real_transaction_and_leaves_projection(conn, accs):
    chk, _ = accs
    ipva = planned.create(
        conn, description="IPVA", amount_cents=-120000, due=date(2026, 12, 15), pattern="detran"
    )
    other = planned.create(
        conn, description="Presente", amount_cents=-20000, due=date(2026, 12, 16)
    )
    add(conn, chk, date(2026, 12, 14), -150000, "Pix DETRAN")  # valor fora da tolerância
    tx = add(conn, chk, date(2026, 12, 16), -121000, "Pix DETRAN CE")
    add(conn, chk, date(2026, 12, 15), -120000, "Pix outra coisa")  # sem o padrão
    gift = add(conn, chk, date(2026, 12, 12), -19000, "Loja")  # sem padrão: só pelo valor
    report = reconcile(conn, today=TODAY)
    assert {p.description for p in report.planned} == {"IPVA", "Presente"}
    assert planned.get(conn, ipva.id).transaction_id == tx.id
    assert planned.get(conn, other.id).transaction_id == gift.id
    assert not any(
        e.kind == "planejado" for e in projection.project(conn, days=30, today=TODAY).events
    )
    # desfazer: volta a pendente e não religa ao mesmo lançamento
    planned.undo(conn, other.id)
    assert planned.match(conn, today=TODAY) == []
    assert not planned.get(conn, other.id).done


def test_match_waits_until_near_due_date(conn, accs):
    chk, _ = accs
    planned.create(conn, description="Viagem", amount_cents=-300000, due=date(2027, 3, 10))
    add(conn, chk, date(2026, 12, 16), -300000, "Agência")
    assert planned.match(conn, today=TODAY) == []


def test_manual_done_and_delete(conn, accs):
    p = planned.create(conn, description="Dentista", amount_cents=-40000, due=TODAY)
    assert planned.mark_done(conn, p.id).done
    assert planned.list_all(conn) == [] and len(planned.list_all(conn, include_done=True)) == 1
    planned.delete(conn, p.id)
    with pytest.raises(planned.PlannedError):
        planned.get(conn, p.id)


def test_limit_shows_account_sporadic(conn, accs):
    chk, _ = accs
    budget.set_limit(conn, 500000)
    add(conn, chk, date(2026, 12, 7), -50000, "Pix amigo")
    add(conn, chk, date(2026, 12, 12), 6250, "Pix recebido")
    add(conn, chk, date(2026, 11, 20), -9999, "Ciclo anterior")
    lim = spending.compute(conn, TODAY)
    assert (lim.sporadic_out_cents, lim.sporadic_in_cents) == (50000, 6250)
    assert lim.spent_cents == 0  # fora do limite


def test_cli_planejado(db_file):
    from financetracker.cli import app

    runner = CliRunner()
    runner.invoke(app, ["conta", "criar", "Nubank", "--tipo", "corrente"])
    r = runner.invoke(app, ["planejado", "criar", "IPVA", "1200", "-d", "15/01/2099"])
    assert r.exit_code == 0 and "planejado 1" in r.output, r.output
    r = runner.invoke(app, ["planejado"])
    assert "IPVA" in r.output and "-R$ 1.200,00" in r.output
    assert "realizado" in runner.invoke(app, ["planejado", "feito", "1"]).output
    assert "nada planejado" in runner.invoke(app, ["planejado", "ls"]).output
    assert "IPVA" in runner.invoke(app, ["planejado", "ls", "--todos"]).output
    assert "pendente" in runner.invoke(app, ["planejado", "desfazer", "1"]).output
    assert "removido" in runner.invoke(app, ["planejado", "rm", "1"]).output
    assert runner.invoke(app, ["planejado", "rm", "1"]).exit_code == 1
