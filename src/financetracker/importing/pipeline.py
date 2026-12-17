"""Pipeline comum a todas as fontes: deduplicar → categorizar → gravar (tudo ou nada)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from ..ledger import Account
from ..rules import Categorizer, register_hit
from ..text import name_key
from .models import ImportedTx, ParsedStatement

FILE_SOURCES = {"ofx", "csv"}


@dataclass
class ImportResult:
    batch_id: int | None
    total: int
    inserted: int
    duplicates: int
    by_category_source: Counter = field(default_factory=Counter)
    skipped: list[str] = field(default_factory=list)
    dry_run: bool = False

    @property
    def uncategorized(self) -> int:
        return self.by_category_source.get("none", 0)


def fingerprint(tx: ImportedTx, occurrence: int) -> str:
    """Id determinístico para linhas sem id na fonte. `occurrence` distingue duas compras
    idênticas no mesmo dia (1ª, 2ª...), e é estável ao reimportar um período que se sobrepõe."""
    key = f"{tx.date.isoformat()}|{tx.amount_cents}|{name_key(tx.description)}|{occurrence}"
    return "fp:" + hashlib.sha256(key.encode()).hexdigest()[:20]


def _external_ids(account: Account, source: str, txs: list[ImportedTx]) -> list[str]:
    ids: list[str] = []
    seen: Counter = Counter()
    occurrences: Counter = Counter()
    for tx in txs:
        if tx.external_id:
            base = tx.external_id
        else:
            occ_key = (tx.date, tx.amount_cents, name_key(tx.description))
            occurrences[occ_key] += 1
            base = fingerprint(tx, occurrences[occ_key])
        # Alguns bancos repetem o FITID dentro do mesmo arquivo: desambigua pela ordem.
        seen[base] += 1
        ext = base if seen[base] == 1 else f"{base}#{seen[base]}"
        # Em arquivos, o id só é único dentro da conta.
        ids.append(f"{account.id}:{ext}" if source in FILE_SOURCES else ext)
    return ids


def import_statement(
    conn: sqlite3.Connection,
    account: Account,
    statement: ParsedStatement,
    *,
    source: str,
    filename: str | None = None,
    provider: str | None = None,
    dry_run: bool = False,
) -> ImportResult:
    """Grava os lançamentos novos de um extrato numa conta. `dry_run` desfaz tudo no fim."""
    categorizer = Categorizer(conn)
    result = ImportResult(
        batch_id=None,
        total=len(statement.transactions),
        inserted=0,
        duplicates=0,
        skipped=list(statement.skipped),
        dry_run=dry_run,
    )
    ext_ids = _external_ids(account, source, statement.transactions)

    conn.execute("BEGIN")
    try:
        batch_id = conn.execute(
            "INSERT INTO import_batches (source, format, filename, account_id) VALUES (?, ?, ?, ?)",
            (source, statement.format, filename, account.id),
        ).lastrowid
        result.batch_id = batch_id
        for tx, ext in zip(statement.transactions, ext_ids, strict=True):
            exists = conn.execute(
                "SELECT 1 FROM transactions WHERE source = ? AND external_id = ?", (source, ext)
            ).fetchone()
            if exists:
                result.duplicates += 1
                continue
            cat = categorizer.categorize(
                description=tx.description,
                amount_cents=tx.amount_cents,
                account_id=account.id,
                counterparty=tx.counterparty,
                mcc=tx.mcc,
                provider=provider,
                provider_category=tx.provider_category,
            )
            conn.execute(
                """INSERT INTO transactions
                   (account_id, date, amount_cents, description, category_id, category_source,
                    status, source, external_id, counterparty, mcc, provider_category,
                    original_amount_cents, original_currency, card_last4, import_batch_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    account.id,
                    tx.date.isoformat(),
                    tx.amount_cents,
                    tx.description,
                    cat.category_id,
                    cat.source,
                    tx.status,
                    source,
                    ext,
                    tx.counterparty,
                    tx.mcc,
                    tx.provider_category,
                    tx.original_amount_cents,
                    tx.original_currency,
                    tx.card_last4,
                    batch_id,
                ),
            )
            if tx.raw:
                conn.execute(
                    """INSERT INTO import_raw (source, external_id, payload) VALUES (?, ?, ?)
                       ON CONFLICT (source, external_id) DO UPDATE SET payload = excluded.payload,
                       fetched_at = datetime('now')""",
                    (source, ext, json.dumps(tx.raw, ensure_ascii=False, default=str)),
                )
            register_hit(conn, cat)
            result.inserted += 1
            result.by_category_source[cat.source] += 1
        conn.execute(
            "UPDATE import_batches SET total = ?, inserted = ?, duplicates = ? WHERE id = ?",
            (result.total, result.inserted, result.duplicates, batch_id),
        )
        conn.execute("ROLLBACK" if dry_run else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    if dry_run:
        result.batch_id = None
    return result
