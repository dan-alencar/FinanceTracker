from datetime import date

import pytest

from financetracker import ledger, rules
from financetracker.rules import Categorizer, RuleError


@pytest.fixture
def acc(conn):
    return ledger.create_account(conn, "Nubank", "corrente")


def cat(conn, name):
    return ledger.find_category(conn, name)


def add(conn, acc, cents, desc, category=None):
    return ledger.add_transaction(
        conn,
        account=acc,
        when=date(2026, 12, 1),
        amount_cents=cents,
        description=desc,
        category=category,
    )


def test_contains_ignores_case_and_accents(conn, acc):
    rules.create_rule(conn, "padaria sao jose", cat(conn, "alimentacao").id)
    result = Categorizer(conn).categorize(
        description="COMPRA PADARIA SÃO JOSÉ", amount_cents=-100, account_id=acc.id
    )
    assert (result.category_id, result.source) == (cat(conn, "alimentacao").id, "rule")


def test_priority_direction_account_and_regex(conn, acc):
    other = ledger.create_account(conn, "BB", "corrente")
    rules.create_rule(conn, "pix", cat(conn, "outros").id, priority=200)
    rules.create_rule(conn, "pix", cat(conn, "outras receitas").id, direction="in")
    rules.create_rule(conn, r"^PIX .*ALUGUEL", cat(conn, "moradia").id, regex=True, priority=10)
    rules.create_rule(conn, "pix", cat(conn, "lazer").id, account_id=other.id, priority=50)
    c = Categorizer(conn)

    def pick(desc, cents, account_id=acc.id):
        return c.categorize(description=desc, amount_cents=cents, account_id=account_id).category_id

    assert pick("PIX enviado", -100) == cat(conn, "outros").id
    assert pick("PIX recebido", 100) == cat(conn, "outras receitas").id
    assert pick("PIX enviado aluguel dezembro", -100) == cat(conn, "moradia").id
    assert pick("PIX enviado", -100, other.id) == cat(conn, "lazer").id


def test_counterparty_and_mcc_fields(conn, acc):
    rules.create_rule(conn, "maria", cat(conn, "lazer").id, field="contraparte")
    rules.create_rule(conn, "5912", cat(conn, "saude").id, field="mcc")
    c = Categorizer(conn)
    assert (
        c.categorize(
            description="Pix", amount_cents=-1, account_id=acc.id, counterparty="Maria Silva"
        ).category_id
        == cat(conn, "lazer").id
    )
    assert (
        c.categorize(description="Loja", amount_cents=-1, account_id=acc.id, mcc="5912").category_id
        == cat(conn, "saude").id
    )


def test_provider_map_falls_back_to_parent_group(conn, acc):
    c = Categorizer(conn)

    def provider(code):
        return c.categorize(
            description="x",
            amount_cents=-1,
            account_id=acc.id,
            provider="pluggy",
            provider_category=code,
        )

    assert provider("19050001").category_id == cat(conn, "transporte").id  # Gas stations -> 19
    assert provider("11020000").category_id == cat(conn, "alimentacao").id  # Food delivery -> 11
    assert provider("05100000").category_id == cat(conn, "pagamento de fatura").id
    assert provider("05070000").source == "none"  # Transfer - PIX: ambíguo de propósito
    assert provider("99999999").source == "none"
    rules.create_rule(conn, "x", cat(conn, "lazer").id)
    assert (
        Categorizer(conn)
        .categorize(
            description="x",
            amount_cents=-1,
            account_id=acc.id,
            provider="pluggy",
            provider_category="19050001",
        )
        .source
        == "rule"
    )  # regra do usuário vence o banco


def test_rule_validation(conn):
    with pytest.raises(RuleError, match="regular"):
        rules.create_rule(conn, "(", 1, regex=True)
    with pytest.raises(RuleError, match="campo"):
        rules.create_rule(conn, "x", 1, field="valor")
    with pytest.raises(RuleError, match="vazio"):
        rules.create_rule(conn, " ", 1)
    with pytest.raises(RuleError, match="não encontrada"):
        rules.delete_rule(conn, 99)


def test_manual_add_uses_rules_and_manual_is_never_overwritten(conn, acc):
    rules.create_rule(conn, "ifood", cat(conn, "alimentacao").id)
    auto = add(conn, acc, -10_00, "ifood almoço")
    assert (auto.category_name, auto.category_source) == ("Alimentação", "rule")
    manual = add(conn, acc, -10_00, "ifood presente", category=cat(conn, "compras"))
    assert manual.category_source == "manual"
    none = add(conn, acc, -10_00, "padaria")
    assert none.category_source == "none"

    rules.create_rule(conn, "ifood", cat(conn, "lazer").id, priority=1)
    rules.create_rule(conn, "padaria", cat(conn, "alimentacao").id)
    assert rules.apply_rules(conn) == 1  # só o sem categoria
    assert rules.apply_rules(conn, only_uncategorized=False) == 1  # o 'rule' muda; manual não
    assert ledger.get_transaction(conn, auto.id).category_name == "Lazer"
    assert ledger.get_transaction(conn, manual.id).category_name == "Compras"
    assert ledger.get_transaction(conn, none.id).category_name == "Alimentação"
    hits = {(r.pattern, r.category_name): r.hits for r in rules.list_rules(conn)}
    assert hits == {
        ("ifood", "Alimentação"): 1,
        ("ifood", "Lazer"): 1,
        ("padaria", "Alimentação"): 1,
    }


def test_editing_category_marks_manual(conn, acc):
    tx = add(conn, acc, -1_00, "x")
    tx = ledger.update_transaction(conn, tx.id, category=cat(conn, "lazer"))
    assert tx.category_source == "manual"
    tx = ledger.update_transaction(conn, tx.id, category=None)
    assert tx.category_source == "none"
