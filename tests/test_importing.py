from datetime import date
from pathlib import Path

import pytest

from financetracker.importing import ImportError_, read_statement
from financetracker.importing.ofx import parse_ofx

FIX = Path(__file__).parent / "fixtures"


def test_ofx_sgml_bb():
    st = read_statement(FIX / "bb_conta.ofx")
    assert st.format == "ofx" and st.is_credit_card is False
    assert st.account_number == "99999-9" and st.currency == "BRL"
    assert [t.amount_cents for t in st.transactions] == [-4590, -12000, 350000, -8999, -1000]
    assert st.transactions[0].date == date(2026, 12, 2)
    assert st.transactions[0].description == "Compra com Cartão - PADARIA SÃO JOSÉ"  # cp1252
    assert len(st.skipped) == 2  # "Saldo Anterior" e "S A L D O"
    # FITID repetido no arquivo é preservado aqui; o pipeline desambigua
    assert [t.external_id for t in st.transactions].count("20261210001") == 2


def test_ofx_xml_credit_card():
    st = read_statement(FIX / "cartao.ofx")
    assert st.is_credit_card is True
    assert [(t.amount_cents, t.description) for t in st.transactions] == [
        (-5990, "STREAMING & CIA"),
        (50000, "PAGAMENTO RECEBIDO"),
    ]


def test_ofx_invalid():
    with pytest.raises(ImportError_, match="não parece ser OFX"):
        parse_ofx(b"OFXHEADER:100\nnada aqui")
    with pytest.raises(ImportError_, match="nenhum lançamento"):
        parse_ofx(b"<OFX><BANKTRANLIST></BANKTRANLIST></OFX>")


def test_nubank_conta_csv():
    st = read_statement(FIX / "nubank_conta.csv")
    assert st.format == "nubank-conta"
    assert [t.amount_cents for t in st.transactions] == [-3250, 150000, -20000]
    assert st.transactions[0].external_id == "6750a1b2-0000-4000-8000-000000000001"
    assert st.transactions[0].date == date(2026, 12, 1)


def test_nubank_cartao_csv_inverts_sign():
    st = read_statement(FIX / "nubank_cartao.csv")
    assert st.format == "nubank-cartao" and st.is_credit_card is True
    assert [t.amount_cents for t in st.transactions] == [-2345, -2345, -5800, 80000]
    assert all(t.external_id is None for t in st.transactions)


def test_generic_csv_semicolon_brl_and_type_column():
    st = read_statement(FIX / "generico_bb.csv")
    assert st.format == "csv"
    assert [(t.amount_cents, t.description) for t in st.transactions] == [
        (-15000, "Pix - Enviado"),
        (123456, "Pix - Recebido"),
    ]
    assert st.skipped == ["Saldo Anterior"]


def test_generic_csv_missing_column(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("quando,quanto\n01/12/2026,10\n")
    with pytest.raises(ImportError_, match="coluna de data"):
        read_statement(f)


def test_invert_sign_option(tmp_path):
    f = tmp_path / "x.csv"
    f.write_text("data,valor,descricao\n01/12/2026,10,mercado\n")
    assert read_statement(f).transactions[0].amount_cents == 1000
    assert read_statement(f, invert_sign=True).transactions[0].amount_cents == -1000


def test_unknown_format(tmp_path):
    f = tmp_path / "x.pdf"
    f.write_bytes(b"%PDF")
    with pytest.raises(ImportError_, match="formato não reconhecido"):
        read_statement(f)
    with pytest.raises(ImportError_, match="não consegui ler"):
        read_statement(tmp_path / "nao-existe.ofx")
