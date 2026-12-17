"""Mascote (humor) e TUI rodando headless via Textual `run_test`."""

from __future__ import annotations

import asyncio
from datetime import date

from financetracker import ledger
from financetracker.db import connect
from financetracker.mascot import SPRITES, Mood, Snapshot, mood_for, snapshot
from financetracker.tui import FinanceApp, Mascot

# --------------------------------------------------------------------------- mascote


def test_sprites_have_consistent_frames():
    for mood in Mood:
        frames = SPRITES[mood]
        assert len(frames) >= 2
        heights = {len(f.splitlines()) for f in frames}
        assert len(heights) == 1, mood


def test_mood_rules():
    assert mood_for(Snapshot()) is Mood.HAPPY
    assert mood_for(Snapshot(uncategorized=3)) is Mood.NEUTRAL
    assert mood_for(Snapshot(has_data=False)) is Mood.NEUTRAL
    assert mood_for(Snapshot(uncategorized=25)) is Mood.WORRIED
    assert mood_for(Snapshot(negative_accounts=1)) is Mood.WORRIED
    assert mood_for(Snapshot(sync_error=True)) is Mood.WORRIED
    assert mood_for(Snapshot(consent_days_left=10)) is Mood.WORRIED
    assert mood_for(Snapshot(consent_days_left=100)) is Mood.HAPPY
    assert mood_for(Snapshot(negative_accounts=1), syncing=True) is Mood.MINING
    assert mood_for(Snapshot(), idle=True) is Mood.SLEEPING


def test_snapshot_from_db(conn):
    today = date(2026, 12, 17)
    assert snapshot(conn, today=today) == Snapshot(has_data=False)
    acc = ledger.create_account(conn, "Nubank", "checking")
    ledger.add_transaction(
        conn, account=acc, when=date(2026, 12, 10), amount_cents=-5000, description="Sem cat xyz"
    )
    snap = snapshot(conn, today=today)
    assert (snap.negative_accounts, snap.uncategorized, snap.has_data) == (1, 1, True)
    assert mood_for(snap) is Mood.WORRIED


# --------------------------------------------------------------------------- TUI


def _seed(db_file):
    conn = connect(db_file)
    acc = ledger.create_account(conn, "Nubank", "checking", opening_balance_cents=100000)
    card = ledger.create_account(conn, "Cartão Nu", "credit_card")
    ledger.add_transaction(
        conn, account=acc, when=date.today(), amount_cents=-4590, description="iFood pedido"
    )
    ledger.add_transaction(
        conn, account=card, when=date.today(), amount_cents=-1200, description="Padaria do bairro"
    )
    conn.close()


def test_tui_dashboard_and_categorize(db_file):
    _seed(db_file)

    async def scenario():
        app = FinanceApp(db_file, animate=False, auto_sync=False)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            balances = str(app.query_one("#balances").render()).replace("\xa0", " ")
            assert "Em conta" in balances and "Nubank" in balances
            assert "Patrimônio" not in balances
            assert "fatura atual" in balances and "próximas faturas" in balances
            assert "ft orcamento limite" in balances
            uncat = app.query_one("#table-uncat")
            assert uncat.row_count == 2
            assert app.query_one(Mascot).mood is Mood.NEUTRAL

            # categoriza o primeiro da aba "Sem categoria"
            app.query_one("#tabs").active = "tab-uncat"
            await pilot.pause()
            uncat.focus()
            await pilot.press("c")
            await pilot.pause()
            await pilot.press("enter")  # primeira categoria da lista
            await pilot.pause()
            assert uncat.row_count == 1

            # filtro da aba principal
            await pilot.press("slash")
            await pilot.press(*"padaria")
            await pilot.pause()
            assert app.query_one("#table-all").row_count == 1

            # sem conexões, sync só avisa
            app.query_one("#table-all").focus()
            await pilot.press("s")
            await pilot.pause()
            assert not app.syncing

            # aba de faturas renderiza o cartão
            app.query_one("#tabs").active = "tab-bills"
            await pilot.pause()
            assert "Cartão Nu" in str(app.query_one("#bills").render())

    asyncio.run(scenario())


def test_tui_create_rule(db_file):
    _seed(db_file)

    async def scenario():
        app = FinanceApp(db_file, animate=False, auto_sync=False)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            app.query_one("#tabs").active = "tab-uncat"
            await pilot.pause()
            app.query_one("#table-uncat").focus()
            await pilot.press("r")
            await pilot.pause()
            prompt = app.screen.query_one("#prompt-input")
            prompt.value = "ifood"
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#table-uncat").row_count == 1

    asyncio.run(scenario())
    conn = connect(db_file)
    from financetracker import rules

    assert [r.pattern for r in rules.list_rules(conn)] == ["ifood"]


def test_auto_sync_only_when_stale(db_file):
    from financetracker.pluggy import add_item

    conn = connect(db_file)
    app = FinanceApp(db_file, animate=False)
    assert not app._sync_is_stale()  # sem conexões
    add_item(conn, "11111111-2222-3333-4444-555555555555")
    assert app._sync_is_stale()  # nunca sincronizou
    conn.execute("UPDATE pluggy_items SET last_sync_at = datetime('now')")
    assert not app._sync_is_stale()
    conn.execute("UPDATE pluggy_items SET last_sync_at = '2020-01-01T00:00:00+00:00'")
    assert app._sync_is_stale()


def test_overdue_recurrence_worries_the_dwarf(conn):
    from financetracker import recurrences

    recurrences.create(
        conn, description="Aluguel", amount_cents=-150000, day=5, start=date(2026, 10, 1)
    )
    snap = snapshot(conn, today=date(2026, 12, 17))
    assert snap.overdue_recurrences == 1
    assert mood_for(snap) is Mood.WORRIED


def test_tui_side_panel_limit(db_file):
    from financetracker import budget

    _seed(db_file)
    conn = connect(db_file)
    conn.execute("UPDATE accounts SET closing_day = 3, due_day = 10 WHERE kind = 'credit_card'")
    conn.execute("UPDATE transactions SET status = 'pending' WHERE amount_cents = -1200")
    ledger.set_default_account(conn, "nubank")
    # R$ 10: a compra de 12,00 no cartão passa; o iFood da conta não conta
    budget.set_limit(conn, 1000)
    conn.close()

    async def scenario():
        app = FinanceApp(db_file, animate=False, auto_sync=False)
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            panel = str(app.query_one("#balances").render()).replace("\xa0", " ")
            assert "R$ 12,00 de R$ 10,00" in panel and "passou" in panel and "120%" in panel
            assert "a pagar (transf.)" in panel
            assert " a " in panel.split("Limite ")[1].splitlines()[0]  # ciclo da fatura
            assert app.query_one(Mascot).mood is Mood.WORRIED

    asyncio.run(scenario())
