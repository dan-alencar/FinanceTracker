"""Cliente HTTP mínimo da API Pluggy (somente leitura)."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterator

import httpx

API_URL = "https://api.pluggy.ai"
KEYRING_SERVICE = "financetracker"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
API_KEY_TTL = 110 * 60  # a chave vale 2 h; renova com folga
MAX_PAGES = 200


class PluggyError(RuntimeError):
    """Falha de comunicação ou resposta inesperada; a mensagem é para o usuário."""


def load_credentials() -> tuple[str, str]:
    """Variáveis PLUGGY_CLIENT_ID/SECRET ou keyring (serviço 'financetracker')."""
    cid = os.environ.get("PLUGGY_CLIENT_ID")
    secret = os.environ.get("PLUGGY_CLIENT_SECRET")
    if not (cid and secret):
        try:
            import keyring

            cid = cid or keyring.get_password(KEYRING_SERVICE, "pluggy_client_id")
            secret = secret or keyring.get_password(KEYRING_SERVICE, "pluggy_client_secret")
        except Exception as exc:  # backend de keyring indisponível
            raise PluggyError(f"não consegui ler o keyring: {exc}") from None
    if not (cid and secret):
        raise PluggyError(
            "credenciais da Pluggy ausentes. Salve com:\n"
            "  keyring set financetracker pluggy_client_id\n"
            "  keyring set financetracker pluggy_client_secret"
        )
    cid, secret = cid.strip(), secret.strip()
    if not UUID_RE.match(cid):
        raise PluggyError("o Client ID salvo não é um UUID; salve de novo no keyring")
    return cid, secret


class PluggyClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        base_url: str = API_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 60.0,
    ):
        self._cid, self._secret = client_id, client_secret
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=timeout)
        self._api_key: str | None = None
        self._api_key_at = 0.0

    @classmethod
    def from_credentials(cls, **kwargs) -> PluggyClient:
        return cls(*load_credentials(), **kwargs)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> PluggyClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ baixo nível

    def _auth(self) -> str:
        if self._api_key and time.monotonic() - self._api_key_at < API_KEY_TTL:
            return self._api_key
        resp = self._send(
            "POST", "/auth", json={"clientId": self._cid, "clientSecret": self._secret}
        )
        key = resp.get("apiKey")
        if not key:
            raise PluggyError("resposta de autenticação sem apiKey")
        self._api_key, self._api_key_at = key, time.monotonic()
        return key

    def _send(self, method: str, path: str, *, retry_auth: bool = False, **kwargs) -> dict:
        headers = {"Accept": "application/json"}
        if retry_auth or path != "/auth":
            headers["X-API-KEY"] = self._auth()
        try:
            resp = self._http.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise PluggyError(f"falha de rede ao chamar a Pluggy ({path}): {exc}") from None
        if resp.status_code == 401 and path != "/auth" and not retry_auth:
            self._api_key = None  # chave expirou antes do previsto: renova e tenta 1 vez
            return self._send(method, path, retry_auth=True, **kwargs)
        if resp.status_code >= 400:
            detail = resp.text[:300]
            if resp.status_code in (401, 403) and path == "/auth":
                raise PluggyError(f"credenciais recusadas pela Pluggy: {detail}")
            raise PluggyError(f"{method} {path} → HTTP {resp.status_code}: {detail}")
        try:
            return resp.json()
        except ValueError:
            raise PluggyError(f"{method} {path}: resposta não é JSON") from None

    def get(self, path: str, **params) -> dict:
        clean = {k: v for k, v in params.items() if v is not None}
        return self._send("GET", path, params=clean)

    # ------------------------------------------------------------------ endpoints

    def get_item(self, item_id: str) -> dict:
        return self.get(f"/items/{item_id}")

    def list_accounts(self, item_id: str) -> list[dict]:
        return self.get("/accounts", itemId=item_id).get("results", [])

    def iter_transactions(self, account_id: str, date_from: str, date_to: str) -> Iterator[dict]:
        """GET /v2/transactions seguindo o cursor `next` (query string pronta)."""
        params = {"accountId": account_id, "dateFrom": date_from, "dateTo": date_to}
        page = self.get("/v2/transactions", **params)
        yield from page.get("results", [])
        for _ in range(MAX_PAGES):
            nxt = page.get("next")
            if not nxt:
                return
            query = dict(httpx.QueryParams(nxt.lstrip("?")))
            query.setdefault("dateFrom", date_from)
            query.setdefault("dateTo", date_to)
            page = self.get("/v2/transactions", **query)
            yield from page.get("results", [])
        raise PluggyError(f"paginação de transações excedeu {MAX_PAGES} páginas")

    def list_bills(self, account_id: str) -> list[dict]:
        return self.get("/bills", accountId=account_id).get("results", [])
