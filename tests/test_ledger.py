from datetime import date

import pytest

from financetracker import ledger
from financetracker.ledger import LedgerError


@pytest.fixture
def nubank(conn):
    return ledger.create_account(conn, "Nubank", "corrente", opening_balance_cents=100_00)


@pytest.fixture
def cartao(conn):
    return ledger.create_account(conn, "Cartão BB", "cartao", closing_day=3, due_day=10)


def add(conn, account, cents, desc="x", when=date(2026, 12, 1), category=None):
    return ledger.add_transaction(
        conn, account=account, when=when, amount_cents=cents, description=desc, category=category
    )


def test_first_account_becomes_default(conn, nubank, cartao):
    assert ledger.find_account(conn, None) == nubank
    assert ledger.set_default_account(conn, "cartao") == cartao
    assert ledger.find_account(conn, None) == cartao


def test_no_default_account(conn):
    with pytest.raises(LedgerError, match="nenhuma conta padrão"):
        ledger.find_account(conn, None)


def test_investment_is_not_default(conn):
    ledger.create_account(conn, "Tesouro", "investimento")
    assert ledger.get_setting(conn, ledger.DEFAULT_ACCOUNT_KEY) is None


def test_account_validation(conn, nubank):
    with pytest.raises(LedgerError, match="já existe"):
        ledger.create_account(conn, "NUBANK", "corrente")
    with pytest.raises(LedgerError, match="tipo de conta inválido"):
        ledger.create_account(conn, "X", "cripto")
    with pytest.raises(LedgerError, match="só se aplica a cartão"):
        ledger.create_account(conn, "Y", "corrente", closing_day=3)
    with pytest.raises(LedgerError, match="dados inválidos"):
        ledger.create_account(conn, "Z", "cartao", closing_day=40)


def test_find_account_by_prefix_accent_and_id(conn, nubank, cartao):
    assert ledger.find_account(conn, "nu") == nubank
    assert ledger.find_account(conn, "CARTAO") == cartao
    assert ledger.find_account(conn, str(cartao.id)) == cartao
    with pytest.raises(LedgerError, match="não encontrada"):
        ledger.find_account(conn, "itau")


def test_find_category_ambiguous(conn):
    assert ledger.find_category(conn, "saude").name == "Saúde"
    with pytest.raises(LedgerError, match="ambígua"):
        ledger.find_category(conn, "co")


def test_balances(conn, nubank, cartao):
    add(conn, nubank, -35_90)
    add(conn, nubank, 3500_00)
    add(conn, cartao, -89_90)
    add(conn, nubank, -1_00, when=date(2099, 1, 1))  # futuro não entra no saldo de hoje
    balances = {a.name: c for a, c in ledger.account_balances(conn, as_of=date(2026, 12, 17))}
    assert balances == {"Nubank": 100_00 - 35_90 + 3500_00, "Cartão BB": -89_90}


def test_pending_does_not_count_in_balance(conn, nubank):
    tx = add(conn, nubank, -50_00)
    conn.execute("UPDATE transactions SET status = 'pending' WHERE id = ?", (tx.id,))
    assert ledger.account_balances(conn, as_of=date(2026, 12, 17))[0][1] == 100_00


def test_add_validation(conn, nubank):
    with pytest.raises(LedgerError, match="zero"):
        add(conn, nubank, 0)
    with pytest.raises(LedgerError, match="descrição"):
        add(conn, nubank, 1, desc="  ")


def test_list_filters_and_order(conn, nubank, cartao):
    food = ledger.find_category(conn, "alimentacao")
    a = add(conn, nubank, -10_00, "almoço", date(2026, 12, 1), food)
    b = add(conn, nubank, -20_00, "uber 100%", date(2026, 12, 5))
    c = add(conn, cartao, -30_00, "jantar", date(2026, 12, 3), food)
    ids = lambda txs: [t.id for t in txs]  # noqa: E731
    assert ids(ledger.list_transactions(conn)) == [b.id, c.id, a.id]
    assert ids(ledger.list_transactions(conn, account=cartao)) == [c.id]
    assert ids(ledger.list_transactions(conn, category=food)) == [c.id, a.id]
    assert ids(ledger.list_transactions(conn, start=date(2026, 12, 2), end=date(2026, 12, 4))) == [
        c.id
    ]
    assert ids(ledger.list_transactions(conn, search="100%")) == [b.id]
    assert ids(ledger.list_transactions(conn, search="%")) == [b.id]  # % é literal
    assert ids(ledger.list_transactions(conn, limit=1)) == [b.id]


def test_update_and_delete(conn, nubank, cartao):
    food = ledger.find_category(conn, "alimentacao")
    tx = add(conn, nubank, -10_00, "almoço", category=food)
    tx = ledger.update_transaction(conn, tx.id, amount_cents=-12_00, account=cartao, note="obs")
    assert (tx.amount_cents, tx.account_id, tx.note, tx.category_id) == (
        -12_00,
        cartao.id,
        "obs",
        food.id,
    )
    tx = ledger.update_transaction(conn, tx.id, category=None, note=None)
    assert tx.category_id is None and tx.note is None
    with pytest.raises(LedgerError, match="zero"):
        ledger.update_transaction(conn, tx.id, amount_cents=0)
    ledger.delete_transaction(conn, tx.id)
    with pytest.raises(LedgerError, match="não encontrado"):
        ledger.get_transaction(conn, tx.id)


def test_create_category(conn):
    cat = ledger.create_category(conn, "Pets", "despesa")
    assert ledger.find_category(conn, "pet") == cat
    with pytest.raises(LedgerError, match="já existe"):
        ledger.create_category(conn, "pets")
