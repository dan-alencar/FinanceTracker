import json
from datetime import date
from pathlib import Path

import pytest

from financetracker import ledger, rules
from financetracker.importing import ImportedTx, ParsedStatement, import_statement, read_statement
from financetracker.importing.pipeline import fingerprint

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def bb(conn):
    return ledger.create_account(conn, "BB", "corrente")


def test_reimport_is_idempotent(conn, bb):
    st = read_statement(FIX / "bb_conta.ofx")
    first = import_statement(conn, bb, st, source="ofx", filename="bb.ofx")
    assert (first.inserted, first.duplicates) == (5, 0)
    second = import_statement(conn, bb, read_statement(FIX / "bb_conta.ofx"), source="ofx")
    assert (second.inserted, second.duplicates) == (0, 5)
    assert ledger.account_balances(conn, as_of=date(2026, 12, 31))[0][1] == 323411  # = LEDGERBAL
    batches = conn.execute("SELECT inserted, duplicates FROM import_batches").fetchall()
    assert [tuple(b) for b in batches] == [(5, 0), (0, 5)]


def test_same_file_id_in_two_accounts_is_not_a_duplicate(conn, bb):
    other = ledger.create_account(conn, "BB 2", "corrente")
    st = read_statement(FIX / "bb_conta.ofx")
    assert import_statement(conn, bb, st, source="ofx").inserted == 5
    assert import_statement(conn, other, st, source="ofx").inserted == 5


def test_identical_rows_without_id_are_kept_and_overlap_dedupes(conn):
    card = ledger.create_account(conn, "Cartão", "cartao")
    st = read_statement(FIX / "nubank_cartao.csv")
    assert import_statement(conn, card, st, source="csv").inserted == 4  # 2 Uber iguais
    # Exportação seguinte que se sobrepõe: mesmas linhas + uma nova
    tx = ImportedTx(date(2026, 12, 6), -1000, "Nova compra")
    st2 = read_statement(FIX / "nubank_cartao.csv")
    st2.transactions.append(tx)
    r = import_statement(conn, card, st2, source="csv")
    assert (r.inserted, r.duplicates) == (1, 4)


def test_fingerprint_depends_on_occurrence():
    tx = ImportedTx(date(2026, 12, 1), -2345, "Uber *Trip")
    assert fingerprint(tx, 1) != fingerprint(tx, 2)
    assert fingerprint(tx, 1) == fingerprint(ImportedTx(date(2026, 12, 1), -2345, "UBER *trip"), 1)


def test_dry_run_writes_nothing(conn, bb):
    r = import_statement(conn, bb, read_statement(FIX / "bb_conta.ofx"), source="ofx", dry_run=True)
    assert r.inserted == 5 and r.batch_id is None
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM import_batches").fetchone()[0] == 0


def test_categorization_and_raw_payload(conn, bb):
    rules.create_rule(conn, "telefone", ledger.find_category(conn, "contas").id)
    st = ParsedStatement(
        format="test",
        transactions=[
            ImportedTx(
                date(2026, 12, 1),
                -100,
                "Posto",
                external_id="a",
                provider_category="19050001",
                raw={"k": 1},
            ),
            ImportedTx(
                date(2026, 12, 1),
                -100,
                "Conta telefone",
                external_id="b",
                provider_category="19050001",
            ),
            ImportedTx(date(2026, 12, 1), -100, "???", external_id="c"),
        ],
    )
    r = import_statement(conn, bb, st, source="pluggy", provider="pluggy")
    assert dict(r.by_category_source) == {"provider": 1, "rule": 1, "none": 1}
    rows = conn.execute(
        "SELECT external_id, category_source FROM transactions ORDER BY external_id"
    ).fetchall()
    assert [tuple(x) for x in rows] == [("a", "provider"), ("b", "rule"), ("c", "none")]
    payload = conn.execute("SELECT payload FROM import_raw WHERE external_id = 'a'").fetchone()[0]
    assert json.loads(payload) == {"k": 1}


def test_failure_rolls_back_everything(conn, bb):
    st = ParsedStatement(
        format="test",
        transactions=[
            ImportedTx(date(2026, 12, 1), -100, "ok", external_id="a"),
            ImportedTx(date(2026, 12, 1), 0, "valor zero viola o CHECK", external_id="b"),
        ],
    )
    with pytest.raises(Exception, match="CHECK"):
        import_statement(conn, bb, st, source="pluggy")
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    assert not conn.in_transaction
