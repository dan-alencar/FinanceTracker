"""Conversão dos objetos da Pluggy para a convenção do app.

Achados da PoC (ADR 0001, "Resultados") aplicados aqui:
- datas vêm em UTC: convertidas para America/Sao_Paulo antes de extrair o dia;
- no cartão o sinal é invertido (compra positiva): negado para "saída negativa";
- em compra internacional, `amount` está na moeda original e
  `amountInAccountCurrency` em BRL: usa o BRL e guarda o original.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from ..importing.models import ImportedTx

LOCAL_TZ = ZoneInfo("America/Sao_Paulo")


def to_cents(value: float | int | str | None) -> int:
    if value is None:
        return 0
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def local_date(iso: str) -> date:
    """'2026-12-03T01:30:00.000Z' -> 02/12 (horário de Brasília). Sem hora: a própria data."""
    if len(iso) <= 10:
        return date.fromisoformat(iso)
    dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.date()
    return dt.astimezone(LOCAL_TZ).date()


def calendar_date(iso: str) -> date:
    """Campos que são só data (vencimento, fechamento) vêm como meia-noite UTC:
    converter o fuso jogaria para o dia anterior. Usa a parte da data como está."""
    return date.fromisoformat(iso[:10])


def is_credit_account(account: dict) -> bool:
    return account.get("type") == "CREDIT"


def _counterparty(tx: dict, amount_cents: int) -> str | None:
    pd = tx.get("paymentData") or {}
    # Saída: interessa quem recebeu; entrada: quem pagou.
    side = pd.get("receiver") if amount_cents < 0 else pd.get("payer")
    if side and side.get("name"):
        return side["name"]
    merchant = tx.get("merchant") or {}
    if merchant.get("businessName"):
        return merchant["businessName"]
    if side:
        doc = side.get("documentNumber") or {}
        if doc.get("value"):
            return f"{doc.get('type', 'DOC')} {doc['value']}"
    return None


def transaction_to_imported(tx: dict, *, credit: bool) -> ImportedTx:
    currency = tx.get("currencyCode") or "BRL"
    in_account = tx.get("amountInAccountCurrency")
    amount = in_account if in_account is not None else tx.get("amount")
    cents = to_cents(amount)
    if credit:
        cents = -cents
    cc = tx.get("creditCardMetadata") or {}
    mcc = cc.get("payeeMCC")
    original = None
    if currency != "BRL" and in_account is not None:
        original = to_cents(tx.get("amount"))
        if credit:
            original = -original
    return ImportedTx(
        date=local_date(tx["date"]),
        amount_cents=cents,
        description=" ".join((tx.get("description") or "lançamento").split()),
        external_id=tx["id"],
        counterparty=_counterparty(tx, cents),
        mcc=str(mcc) if mcc is not None else None,
        provider_category=tx.get("categoryId"),
        original_amount_cents=original,
        original_currency=currency if original is not None else None,
        card_last4=(cc.get("cardNumber") or None),
        status="pending" if tx.get("status") == "PENDING" else "posted",
        raw=tx,
    )


def card_extras(tx: dict) -> dict:
    """Campos de cartão que o pipeline genérico não conhece (fatura, parcela, data da compra)."""
    cc = tx.get("creditCardMetadata") or {}
    purchase = cc.get("purchaseDate")
    return {
        "bill_external_id": cc.get("billId"),
        "installment_n": cc.get("installmentNumber"),
        "installment_total": cc.get("totalInstallments"),
        "purchase_date": local_date(purchase).isoformat() if purchase else None,
    }


def bill_to_row(bill: dict) -> dict:
    charges = sum(to_cents(c.get("amount")) for c in bill.get("financeCharges") or [])
    paid = sum(to_cents(p.get("amount")) for p in bill.get("payments") or [])
    return {
        "external_id": bill["id"],
        "closing_date": calendar_date(bill["billClosingDate"]).isoformat(),
        "due_date": calendar_date(bill["dueDate"]).isoformat(),
        "total_cents": to_cents(bill.get("totalAmount")),
        "minimum_cents": to_cents(bill.get("minimumPaymentAmount"))
        if bill.get("minimumPaymentAmount") is not None
        else None,
        "charges_cents": charges,
        "paid_cents": paid,
    }


def account_balance_cents(account: dict) -> int:
    """Saldo na convenção do app: no cartão, o saldo da Pluggy é a fatura aberta (dívida)."""
    cents = to_cents(account.get("balance"))
    return -cents if is_credit_account(account) else cents
