"""Sync com a Pluggy contra um servidor falso (dados sintéticos no formato observado na PoC)."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from financetracker import ledger
from financetracker.pluggy import PluggyClient, PluggyError, add_item, sync_all
from financetracker.pluggy.mapping import local_date, transaction_to_imported

ITEM = "11111111-2222-3333-4444-555555555555"
CHK = "aaaaaaaa-0000-0000-0000-000000000001"
CARD = "aaaaaaaa-0000-0000-0000-000000000002"
TODAY = date(2026, 12, 17)


def tx(id, when, amount, desc, *, status="POSTED", cat="11020000", account=CHK, **extra):
    base = {
        "id": id,
        "date": when,
        "amount": amount,
        "amountInAccountCurrency": None,
        "currencyCode": "BRL",
        "description": desc,
        "descriptionRaw": desc,
        "categoryId": cat,
        "category": "x",
        "status": status,
        "type": "DEBIT" if amount < 0 else "CREDIT",
        "accountId": account,
        "paymentData": None,
        "creditCardMetadata": None,
        "merchant": None,
    }
    base.update(extra)
    return base


def card_tx(id, when, amount, desc, *, status="POSTED", bill=None, inst=None, **extra):
    cc = {
        "cardNumber": "1234",
        "payeeMCC": 5812,
        "billId": bill,
        "billForecastDate": "2027-01",
        "paymentType": "SINGLE",
    }
    if inst:
        cc.update(
            installmentNumber=inst[0],
            totalInstallments=inst[1],
            purchaseDate="2026-10-05T15:00:00.000Z",
            paymentType="INSTALLMENT",
        )
    return tx(id, when, amount, desc, status=status, account=CARD, creditCardMetadata=cc, **extra)


class FakePluggy:
    def __init__(self):
        self.item = {
            "id": ITEM,
            "status": "UPDATED",
            "consentExpiresAt": "2027-12-17T16:13:08.871Z",
            "lastUpdatedAt": "2026-12-17T16:01:28.201Z",
        }
        self.accounts = [
            {
                "id": CHK,
                "type": "BANK",
                "subtype": "CHECKING_ACCOUNT",
                "name": "Conta",
                "marketingName": "Nubank",
                "balance": 1000.00,
                "bankData": {"automaticallyInvestedBalance": 250.00},
            },
            {
                "id": CARD,
                "type": "CREDIT",
                "subtype": "CREDIT_CARD",
                "name": "Nubank Ultravioleta",
                "balance": 430.50,
                "creditData": {"balanceDueDate": "2027-01-10"},
            },
        ]
        self.txs = {
            CHK: [
                tx(
                    "c1",
                    "2026-12-01T12:00:00.000Z",
                    3500.00,
                    "Salário",
                    cat="01000000",
                    paymentData={
                        "payer": {"name": None, "documentNumber": {"type": "CNPJ", "value": "00"}},
                        "receiver": None,
                        "paymentMethod": "TEF",
                    },
                ),
                # 01:30 UTC de 03/12 = 22:30 de 02/12 em Brasília
                tx("c2", "2026-12-03T01:30:00.000Z", -45.90, "iFood", cat="11020000"),
                tx(
                    "c3",
                    "2026-12-05T12:00:00.000Z",
                    -200.00,
                    "Pix enviado",
                    cat="05070000",
                    paymentData={
                        "receiver": {"name": "Fulano"},
                        "payer": None,
                        "paymentMethod": "PIX",
                    },
                ),
            ],
            CARD: [
                card_tx(
                    "k1", "2026-11-20T12:00:00.000Z", 100.00, "Mercado", cat="10000000", bill="b1"
                ),
                card_tx(
                    "k2",
                    "2026-11-25T12:00:00.000Z",
                    50.00,
                    "Loja parcelada",
                    cat="08000000",
                    bill="b1",
                    inst=(2, 3),
                ),
                card_tx(
                    "k3",
                    "2026-11-28T12:00:00.000Z",
                    -300.00,
                    "Pagamento recebido",
                    cat="05100000",
                    bill="b1",
                ),
                card_tx(
                    "k4",
                    "2026-12-10T12:00:00.000Z",
                    20.00,
                    "Netflix",
                    cat="09000000",
                    currencyCode="USD",
                    amountInAccountCurrency=110.00,
                ),
                card_tx(
                    "k5",
                    "2026-12-12T12:00:00.000Z",
                    30.50,
                    "Padaria",
                    cat="11000000",
                    status="PENDING",
                ),
            ],
        }
        self.bills = [
            {
                "id": "b1",
                "dueDate": "2026-12-10T00:00:00.000Z",
                "billClosingDate": "2026-12-03T00:00:00.000Z",
                "totalAmount": 150.00,
                "minimumPaymentAmount": 15.0,
                "financeCharges": [{"type": "IOF", "amount": 1.25}],
                "payments": [{"amount": 300.00}],
            },
            {
                "id": "b0",
                "dueDate": "2026-11-10T00:00:00.000Z",
                "billClosingDate": "2026-11-03T00:00:00.000Z",
                "totalAmount": 300.00,
                "minimumPaymentAmount": 30.0,
                "financeCharges": [],
                "payments": [],
            },
        ]
        self.calls: list[str] = []
        self.auth_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}?{request.url.query.decode()}")
        if path == "/auth":
            body = json.loads(request.content)
            if body["clientSecret"] != "segredo":
                return httpx.Response(401, json={"message": "bad"})
            self.auth_calls += 1
            return httpx.Response(200, json={"apiKey": "k"})
        assert request.headers.get("X-API-KEY") == "k"
        if path == f"/items/{ITEM}":
            return httpx.Response(200, json=self.item)
        if path == "/accounts":
            return httpx.Response(200, json={"results": self.accounts})
        if path == "/v2/transactions":
            q = request.url.params
            items = self.txs[q["accountId"]]
            # paginação: 2 por página, cursor "after"
            start = int(q.get("after", 0))
            page = items[start : start + 2]
            nxt = (
                f"?accountId={q['accountId']}&after={start + 2}" if start + 2 < len(items) else None
            )
            assert q["dateFrom"] and q["dateTo"]
            return httpx.Response(200, json={"results": page, "next": nxt})
        if path == "/bills":
            return httpx.Response(200, json={"results": self.bills})
        return httpx.Response(404, json={"message": "not found"})


@pytest.fixture
def fake():
    return FakePluggy()


@pytest.fixture
def client(fake):
    c = PluggyClient(ITEM, "segredo", transport=httpx.MockTransport(fake.handler))
    yield c
    c.close()


@pytest.fixture
def synced(conn, client, fake):
    add_item(conn, ITEM, "Nubank")
    report = sync_all(conn, client, today=TODAY)
    assert report.ok, report.items[0].error
    return report


def by_ext(conn, ext):
    return conn.execute("SELECT * FROM transactions WHERE external_id = ?", (ext,)).fetchone()


# --------------------------------------------------------------------------- mapeamento


def test_local_date_converts_utc_to_brasilia():
    assert local_date("2026-12-03T01:30:00.000Z") == date(2026, 12, 2)
    assert local_date("2026-12-03T12:00:00.000Z") == date(2026, 12, 3)
    assert local_date("2026-12-03") == date(2026, 12, 3)


def test_card_sign_is_inverted_and_foreign_currency_uses_brl():
    imp = transaction_to_imported(
        card_tx(
            "x",
            "2026-12-10T12:00:00.000Z",
            20.0,
            "Netflix",
            currencyCode="USD",
            amountInAccountCurrency=110.0,
        ),
        credit=True,
    )
    assert (imp.amount_cents, imp.original_amount_cents, imp.original_currency) == (
        -11000,
        -2000,
        "USD",
    )
    assert (imp.mcc, imp.card_last4) == ("5812", "1234")


# --------------------------------------------------------------------------- sync


def test_first_sync_creates_accounts_and_matches_bank(conn, synced, fake):
    item = synced.items[0]
    assert item.date_from == date(2025, 12, 17)  # 365 dias no 1º sync
    chk, card = item.accounts
    assert (chk.name, chk.created, chk.inserted) == ("Nubank", True, 3)
    assert (card.name, card.created, card.inserted, card.bills) == (
        "Cartão Nubank",  # apelido da conexão, não o nome comercial longo
        True,
        5,
        2,
    )
    assert chk.invested_cents == 25000
    # saldos do app batem com o banco (saldo inicial ajustado na criação)
    assert chk.app_balance_cents == chk.bank_balance_cents == 100000
    assert card.app_balance_cents == card.bank_balance_cents == -43050
    assert not chk.balance_diff_cents and not card.balance_diff_cents
    assert fake.auth_calls == 1  # a chave da API é reutilizada entre as chamadas


def test_sync_details(conn, synced):
    assert by_ext(conn, "c2")["date"] == "2026-12-02"  # fuso
    assert by_ext(conn, "c2")["amount_cents"] == -4590
    c3 = by_ext(conn, "c3")
    assert c3["counterparty"] == "Fulano" and c3["category_id"] is None  # Transfer - PIX: ambíguo
    assert by_ext(conn, "c1")["counterparty"] == "CNPJ 00"
    k1, k2, k3, k5 = (by_ext(conn, e) for e in ("k1", "k2", "k3", "k5"))
    assert (k1["amount_cents"], k3["amount_cents"]) == (-10000, 30000)  # sinal do cartão
    assert (k2["installment_n"], k2["installment_total"], k2["purchase_date"]) == (
        2,
        3,
        "2026-10-05",
    )
    assert k5["status"] == "pending" and k5["bill_id"] is None
    bill = conn.execute("SELECT * FROM card_bills WHERE external_id = 'b1'").fetchone()
    assert k1["bill_id"] == bill["id"]
    assert (bill["total_cents"], bill["charges_cents"], bill["paid_cents"]) == (15000, 125, 30000)
    names = dict(
        conn.execute(
            "SELECT t.external_id, c.name FROM transactions t "
            "JOIN categories c ON c.id = t.category_id"
        ).fetchall()
    )
    assert names["k3"] == "Pagamento de fatura" and names["c2"] == "Alimentação"
    card = ledger.find_account(conn, "cartao")
    assert (card.closing_day, card.due_day) == (3, 10)


def test_resync_is_idempotent(conn, client, synced):
    report = sync_all(conn, client, today=TODAY)
    chk, card = report.items[0].accounts
    assert (chk.inserted, chk.updated, card.inserted, card.updated) == (0, 0, 0, 0)
    assert not chk.created and report.items[0].date_from == date(2026, 11, 12)  # incremental


def test_pending_posted_and_id_change(conn, client, fake, synced):
    padaria = by_ext(conn, "k5")
    lazer = ledger.find_category(conn, "lazer")
    ledger.update_transaction(conn, padaria["id"], category=lazer, note="com a família")
    # 1) mesmo id virou POSTED com valor ajustado; 2) uma pendente nova troca de id depois
    fake.txs[CARD][4] = card_tx(
        "k5", "2026-12-12T12:00:00.000Z", 31.00, "Padaria", cat="11000000", bill="b2"
    )
    fake.txs[CARD].append(card_tx("k6", "2026-12-14T12:00:00.000Z", 12.0, "Café", status="PENDING"))
    sync_all(conn, client, today=TODAY)
    k5 = by_ext(conn, "k5")
    assert (k5["status"], k5["amount_cents"], k5["category_source"]) == ("posted", -3100, "manual")
    k6 = by_ext(conn, "k6")
    ledger.update_transaction(conn, k6["id"], category=lazer)

    fake.txs[CARD][-1] = card_tx("k6-novo", "2026-12-15T12:00:00.000Z", 12.0, "Café")
    report = sync_all(conn, client, today=TODAY)
    card = report.items[0].accounts[1]
    assert card.removed_pending == 1 and by_ext(conn, "k6") is None
    novo = by_ext(conn, "k6-novo")
    assert (novo["category_id"], novo["category_source"]) == (lazer.id, "manual")  # herdou


def test_checking_divergence_is_reported_not_hidden(conn, client, fake, synced):
    fake.accounts[0]["balance"] = 1010.00
    chk = sync_all(conn, client, today=TODAY).items[0].accounts[0]
    assert chk.balance_diff_cents == 1000


def test_login_error_and_bad_credentials(conn, client, fake, synced):
    fake.item["status"] = "LOGIN_ERROR"
    report = sync_all(conn, client, today=TODAY)
    assert not report.ok and "meu.pluggy.ai" in report.items[0].error
    row = conn.execute("SELECT last_sync_error FROM pluggy_items").fetchone()
    assert "LOGIN_ERROR" in row[0]
    bad = PluggyClient(ITEM, "errado", transport=httpx.MockTransport(fake.handler))
    with pytest.raises(PluggyError, match="credenciais recusadas"):
        bad.get_item(ITEM)


def test_add_item_validates_and_requires_items(conn, client):
    with pytest.raises(PluggyError, match="nenhuma conexão"):
        sync_all(conn, client, today=TODAY)
    with pytest.raises(PluggyError, match="inválido"):
        add_item(conn, "ITEM_ID_NUBANK")


def test_manual_rule_beats_provider_on_sync(conn, client, fake):
    from financetracker import rules

    rules.create_rule(conn, "ifood", ledger.find_category(conn, "lazer").id)
    add_item(conn, ITEM)
    sync_all(conn, client, today=TODAY)
    assert by_ext(conn, "c2")["category_source"] == "rule"


def test_cli_sync_faturas_and_pluggy_ls(db_file, fake, monkeypatch):
    from typer.testing import CliRunner

    from financetracker.cli import app

    monkeypatch.setattr(
        PluggyClient,
        "from_credentials",
        classmethod(
            lambda cls, **kw: PluggyClient(
                ITEM, "segredo", transport=httpx.MockTransport(fake.handler)
            )
        ),
    )
    runner = CliRunner()

    def run(app, args):
        result = runner.invoke(app, args)
        result.text = " ".join(result.output.split())  # Rich quebra linhas em 80 colunas
        return result

    assert run(app, ["pluggy", "adicionar", ITEM, "--nome", "Nubank"]).exit_code == 0
    r = run(app, ["sync"])
    assert r.exit_code == 0, r.text
    assert "Nubank" in r.text and "nova conta" in r.text and "2 fatura(s)" in r.text
    assert "caixinhas" in r.text
    r = run(app, ["faturas"])
    assert "fatura aberta" in r.text and "R$ 30,50" in r.text and "10/12/2026" in r.text
    r = run(app, ["pluggy", "ls"])
    assert "UPDATED" in r.text and "17/12/2027" in r.text
    r = run(app, ["conta", "renomear", "cartao", "Cartão Nu"])
    assert r.exit_code == 0 and "Cartão Nu" in r.text
    fake.item["status"] = "OUTDATED"
    r = run(app, ["sync"])
    assert r.exit_code == 1 and "meu.pluggy.ai" in r.text


def test_sync_links_bill_payment(conn, client, fake):
    fake.txs[CHK].append(
        tx("c4", "2026-11-28T15:00:00.000Z", -300.00, "Pagamento de fatura", cat="05000000")
    )
    add_item(conn, ITEM)
    report = sync_all(conn, client, today=TODAY)
    assert report.reconcile.bill_payments == 1
    c4, k3 = by_ext(conn, "c4"), by_ext(conn, "k3")
    assert c4["transfer_id"] and c4["transfer_id"] == k3["transfer_id"]
    assert c4["category_id"] == k3["category_id"]
    # re-sync não desfaz a categoria nem o vínculo
    sync_all(conn, client, today=TODAY)
    assert by_ext(conn, "c4")["transfer_id"] == c4["transfer_id"]
    assert by_ext(conn, "c4")["category_id"] == c4["category_id"]
