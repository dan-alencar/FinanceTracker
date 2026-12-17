"""Conciliação: roda depois de cada sync/importação (e via `ft conciliar`)."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from . import recurrences, transfers


@dataclass
class ReconcileReport:
    transfers: int = 0
    bill_payments: int = 0
    ambiguous_transfers: int = 0
    recurrences: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.transfers or self.recurrences)


def reconcile(conn: sqlite3.Connection, *, today: date | None = None) -> ReconcileReport:
    conn.execute("BEGIN")
    try:
        link = transfers.auto_link(conn)
        matched = recurrences.match(conn, today=today)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return ReconcileReport(
        transfers=link.linked,
        bill_payments=link.bill_payments,
        ambiguous_transfers=link.ambiguous,
        recurrences=matched,
    )
