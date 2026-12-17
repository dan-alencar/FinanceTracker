#!/usr/bin/env python3
"""Prova de conceito: o que o Meu Pluggy devolve das minhas contas (Nubank, BB)?

Só biblioteca padrão (roda no Python 3.9+), somente leitura.

Credenciais (nunca em arquivo versionado), na ordem de busca:
  1. Variáveis de ambiente PLUGGY_CLIENT_ID e PLUGGY_CLIENT_SECRET.
  2. Chaveiro do sistema, se o pacote `keyring` estiver instalado:
       keyring set financetracker pluggy_client_id
       keyring set financetracker pluggy_client_secret

Item IDs (um por banco conectado via conector "MeuPluggy" no dashboard.pluggy.ai):
  argumentos da linha de comando ou PLUGGY_ITEM_IDS="uuid1,uuid2".

Uso:
  python3 poc/pluggy_poc.py [--days 90] [--sample 5] [--no-dump] ITEM_ID [ITEM_ID ...]

Respostas brutas são salvas (para modelar o banco de dados) FORA do repositório,
em ~/.local/share/financetracker/poc/<timestamp>/, com permissão 700.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import re

API = "https://api.pluggy.ai"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
KEYRING_SERVICE = "financetracker"
MAX_PAGES = 100


# --------------------------------------------------------------------------- HTTP

class PluggyError(RuntimeError):
    pass


def _request(method: str, path: str, api_key: str | None = None, body: dict | None = None,
             params: dict | None = None) -> dict:
    url = path if path.startswith("http") else API + path
    if params:
        sep = "&" if "?" in url else "?"
        url += sep + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if api_key:
        req.add_header("X-API-KEY", api_key)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise PluggyError(f"{method} {path} -> HTTP {exc.code}: {detail}") from None


def get_credentials() -> tuple[str, str]:
    cid = os.environ.get("PLUGGY_CLIENT_ID")
    secret = os.environ.get("PLUGGY_CLIENT_SECRET")
    if not (cid and secret):
        try:
            import keyring  # type: ignore
            cid = cid or keyring.get_password(KEYRING_SERVICE, "pluggy_client_id")
            secret = secret or keyring.get_password(KEYRING_SERVICE, "pluggy_client_secret")
        except ImportError:
            pass
    if not (cid and secret):
        sys.exit("Credenciais ausentes: defina PLUGGY_CLIENT_ID/PLUGGY_CLIENT_SECRET "
                 "ou salve-as no keyring (veja o cabeçalho do script).")
    cid, secret = cid.strip(), secret.strip()
    if not UUID_RE.match(cid):
        sys.exit(f"O Client ID salvo não é um UUID (tem {len(cid)} caracteres; o esperado são 36, "
                 "como 1a2b3c4d-....). Salve de novo: keyring set financetracker pluggy_client_id "
                 "(no prompt oculto, cole com Ctrl+Shift+V).")
    if len(secret) < 20:
        sys.exit(f"O Client Secret salvo parece incompleto ({len(secret)} caracteres). Salve de novo: "
                 "keyring set financetracker pluggy_client_secret")
    return cid, secret


def authenticate(cid: str, secret: str) -> str:
    return _request("POST", "/auth", body={"clientId": cid, "clientSecret": secret})["apiKey"]


def list_transactions(api_key: str, account_id: str, date_from: str, date_to: str) -> list[dict]:
    """Percorre GET /v2/transactions seguindo o cursor `next`."""
    base_params = {"accountId": account_id, "dateFrom": date_from, "dateTo": date_to}
    page = _request("GET", "/v2/transactions", api_key, params=base_params)
    results = list(page.get("results", []))
    pages = 1
    while page.get("next") and pages < MAX_PAGES:
        nxt = page["next"]
        query = urllib.parse.parse_qs(nxt.lstrip("?"))
        extra = {k: v for k, v in (("dateFrom", date_from), ("dateTo", date_to)) if k not in query}
        page = _request("GET", "/v2/transactions" + nxt, api_key, params=extra or None)
        results.extend(page.get("results", []))
        pages += 1
    return results


def try_get(label: str, fn):
    """Endpoints opcionais: falha vira observação no relatório, não erro fatal."""
    try:
        return fn(), None
    except PluggyError as exc:
        return None, f"{label}: {exc}"


# --------------------------------------------------------------------------- Relatório

def brl(value) -> str:
    if value is None:
        return "—"
    s = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def presence(txs: list[dict], getter) -> str:
    if not txs:
        return "—"
    n = sum(1 for t in txs if getter(t) not in (None, "", {}, []))
    return f"{n}/{len(txs)} ({100 * n // len(txs)}%)"


def cc(t: dict) -> dict:
    return t.get("creditCardMetadata") or {}


def report_transactions(txs: list[dict], sample: int, is_credit: bool) -> None:
    print(f"      transações: {len(txs)}")
    if not txs:
        return
    dates = sorted(t.get("date", "")[:10] for t in txs)
    print(f"      período real: {dates[0]} → {dates[-1]}")
    print(f"      status: {dict(Counter(t.get('status') for t in txs))}")
    print(f"      tipo: {dict(Counter(t.get('type') for t in txs))}")
    print(f"      sinal do amount: +{sum(1 for t in txs if (t.get('amount') or 0) > 0)} "
          f"/ -{sum(1 for t in txs if (t.get('amount') or 0) < 0)}")
    print("      preenchimento de campos:")
    fields = {
        "category": lambda t: t.get("category"),
        "merchant": lambda t: t.get("merchant"),
        "descriptionRaw": lambda t: t.get("descriptionRaw"),
        "paymentData": lambda t: t.get("paymentData"),
        "operationType": lambda t: t.get("operationType"),
        "balance": lambda t: t.get("balance"),
    }
    if is_credit:
        fields.update({
            "cc.installmentNumber": lambda t: cc(t).get("installmentNumber"),
            "cc.totalInstallments": lambda t: cc(t).get("totalInstallments"),
            "cc.purchaseDate": lambda t: cc(t).get("purchaseDate"),
            "cc.billId": lambda t: cc(t).get("billId"),
        })
    for name, getter in fields.items():
        print(f"        {name:<22} {presence(txs, getter)}")
    cats = Counter(t.get("category") for t in txs if t.get("category"))
    if cats:
        print(f"      categorias mais comuns: {cats.most_common(8)}")
    print(f"      amostra ({min(sample, len(txs))} mais recentes):")
    for t in sorted(txs, key=lambda t: t.get("date", ""), reverse=True)[:sample]:
        extra = ""
        if is_credit and cc(t):
            m = cc(t)
            if m.get("totalInstallments"):
                extra = f" [{m.get('installmentNumber', '?')}/{m['totalInstallments']}]"
        print(f"        {t.get('date', '')[:10]}  {brl(t.get('amount')):>14}  "
              f"{t.get('status', ''):<7} {(t.get('category') or '-')[:18]:<18} "
              f"{(t.get('description') or '')[:40]}{extra}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("items", nargs="*", help="Item IDs do Pluggy")
    ap.add_argument("--days", type=int, default=90, help="janela de transações (padrão: 90)")
    ap.add_argument("--sample", type=int, default=5, help="transações de amostra por conta")
    ap.add_argument("--no-dump", action="store_true", help="não salvar JSON bruto")
    args = ap.parse_args()

    items = args.items or [i.strip() for i in os.environ.get("PLUGGY_ITEM_IDS", "").split(",") if i.strip()]
    if not items:
        sys.exit("Informe os Item IDs (argumentos ou PLUGGY_ITEM_IDS).")
    invalid = [i for i in items if not UUID_RE.match(i)]
    if invalid:
        sys.exit(f"Item ID(s) inválido(s): {', '.join(invalid)}. Use os UUIDs reais das conexões "
                 "MeuPluggy, que aparecem na lista de conexões da aplicação em dashboard.pluggy.ai.")

    dump_dir = None
    if not args.no_dump:
        data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        dump_dir = data_home / "financetracker" / "poc" / datetime.now().strftime("%Y%m%d-%H%M%S")
        dump_dir.mkdir(parents=True, exist_ok=True)
        for p in (dump_dir, dump_dir.parent, dump_dir.parent.parent):
            p.chmod(0o700)

    def dump(name: str, payload) -> None:
        if dump_dir is not None:
            path = dump_dir / f"{name}.json"
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
            path.chmod(0o600)

    api_key = authenticate(*get_credentials())
    print("✔ autenticado na Pluggy\n")

    date_to = date.today()
    date_from = date_to - timedelta(days=args.days)
    notes: list[str] = []

    for item_id in items:
        item, err = try_get(f"item {item_id}", lambda: _request("GET", f"/items/{item_id}", api_key))
        if err:
            notes.append(err)
            print(f"✘ item {item_id}: {err}\n")
            continue
        dump(f"item-{item_id}", item)
        connector = (item.get("connector") or {}).get("name")
        print(f"■ ITEM {item_id}")
        print(f"  conector: {connector}  status: {item.get('status')}  "
              f"execução: {item.get('executionStatus')}")
        print(f"  última atualização: {item.get('lastUpdatedAt')}  "
              f"consentimento expira: {item.get('consentExpiresAt', 'não informado')}")

        accounts = _request("GET", "/accounts", api_key, params={"itemId": item_id}).get("results", [])
        dump(f"accounts-{item_id}", accounts)
        for acc in accounts:
            is_credit = acc.get("type") == "CREDIT"
            bank = acc.get("bankData") or {}
            credit = acc.get("creditData") or {}
            print(f"\n  ▸ CONTA {acc.get('name')} ({acc.get('type')}/{acc.get('subtype')})  id={acc.get('id')}")
            print(f"      saldo: {brl(acc.get('balance'))}  transferNumber: {bank.get('transferNumber', '—')}")
            if bank.get("automaticallyInvestedBalance"):
                print(f"      investido automaticamente: {brl(bank['automaticallyInvestedBalance'])} "
                      "(BB: já incluso no saldo)")
            if is_credit:
                print(f"      limite: {brl(credit.get('creditLimit'))}  disponível: "
                      f"{brl(credit.get('availableCreditLimit'))}  vencimento: {credit.get('balanceDueDate')}")

            txs, err = try_get("transações", lambda: list_transactions(
                api_key, acc["id"], date_from.isoformat(), date_to.isoformat()))
            if err:
                notes.append(err)
                print(f"      ✘ {err}")
            else:
                dump(f"transactions-{acc['id']}", txs)
                report_transactions(txs, args.sample, is_credit)

            if is_credit:
                bills, err = try_get("faturas", lambda: _request(
                    "GET", "/bills", api_key, params={"accountId": acc["id"]}).get("results", []))
                if err:
                    notes.append(err)
                    print(f"      ✘ {err}")
                else:
                    dump(f"bills-{acc['id']}", bills)
                    print(f"      faturas: {len(bills)}")
                    for b in sorted(bills, key=lambda b: b.get("dueDate") or "", reverse=True)[:4]:
                        print(f"        venc. {str(b.get('dueDate'))[:10]}  fech. "
                              f"{str(b.get('billClosingDate') or b.get('closeDate'))[:10]}  "
                              f"total {brl(b.get('totalAmount'))}")

        invs, err = try_get("investimentos", lambda: _request(
            "GET", "/investments", api_key, params={"itemId": item_id}).get("results", []))
        if err:
            notes.append(err)
        else:
            dump(f"investments-{item_id}", invs)
            print(f"\n  investimentos: {len(invs)}")
            for inv in invs[:10]:
                print(f"    {inv.get('type')}/{inv.get('subtype')}  {(inv.get('name') or '')[:40]}  "
                      f"{brl(inv.get('balance'))}")
        print()

    if notes:
        print("Observações (endpoints indisponíveis ou com erro):")
        for n in notes:
            print(f"  - {n}")
    if dump_dir is not None:
        print(f"\nJSON bruto salvo em: {dump_dir}  (contém dados pessoais; não versionar)")


if __name__ == "__main__":
    try:
        main()
    except PluggyError as exc:
        sys.exit(f"Erro na API Pluggy: {exc}")
