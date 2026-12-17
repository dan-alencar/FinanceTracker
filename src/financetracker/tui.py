"""Interface de terminal (Textual): painel com saldos, lançamentos, revisão de categorias,
faturas e o anão guardião do tesouro.

Atalhos: s sincronizar · c categorizar · r criar regra · / filtrar · a animação · q sair.
"""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    OptionList,
    Static,
    TabbedContent,
    TabPane,
)
from textual.widgets.option_list import Option

from . import (
    budget,
    config,
    goals,
    installments,
    ledger,
    projection,
    recurrences,
    rules,
    spending,
)
from .backup import open_db
from .db import connect
from .mascot import COLORS, SPRITES, Mood, mood_for, snapshot
from .money import format_brl

IDLE_SECONDS = 120
FRAME_SECONDS = 0.7
ROW_LIMIT = 300


def animations_enabled() -> bool:
    if os.environ.get("NO_COLOR") or os.environ.get("FT_SEM_ANIMACAO"):
        return False
    return bool(config.get("tui.animacao"))


# --------------------------------------------------------------------------- widgets


class Mascot(Static):
    """Anão animado. Só reage: muda de expressão conforme o humor."""

    def __init__(self, *, animate: bool = True, **kwargs):
        super().__init__(**kwargs)
        self.mood = Mood.NEUTRAL
        self.frame = 0
        self.animate = animate

    def on_mount(self) -> None:
        self.set_interval(FRAME_SECONDS, self._tick)
        self._paint()

    def set_mood(self, mood: Mood) -> None:
        if mood is not self.mood:
            self.mood, self.frame = mood, 0
            self._paint()

    def _tick(self) -> None:
        if self.animate:
            self.frame = (self.frame + 1) % len(SPRITES[self.mood])
            self._paint()

    def _paint(self) -> None:
        sprite = SPRITES[self.mood][self.frame]
        width = max(len(line) for line in sprite.splitlines())
        body = "\n".join(line.ljust(width) for line in sprite.splitlines())
        self.update(Text(body, style=f"bold {COLORS[self.mood]}"))


NBSP = "\u00a0"  # o Textual descarta espaços comuns nas bordas de trechos com estilo


def _pad(text: str, width: int, *, right: bool = False) -> str:
    text = text[:width]
    return text.rjust(width, NBSP) if right else text.ljust(width, NBSP)


def _sep(text: str) -> str:
    return text.replace(" ", NBSP)


def _money_text(cents: int) -> Text:
    style = "green" if cents > 0 else "red" if cents < 0 else "dim"
    return Text(format_brl(cents), style=style)


class CategoryPicker(ModalScreen[int | None]):
    BINDINGS: ClassVar = [Binding("escape", "dismiss(None)", "cancelar")]

    def __init__(self, categories: list[ledger.Category], title: str):
        super().__init__()
        self.categories, self.title_text = categories, title

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.title_text, id="dialog-title")
            yield OptionList(
                *[
                    Option(
                        f"{c.name} [dim]({ledger.CATEGORY_KIND_LABELS[c.kind].lower()})[/]",
                        id=str(c.id),
                    )
                    for c in self.categories
                ],
                Option("[dim]— sem categoria —[/]", id="none"),
            )

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        oid = event.option.id
        self.dismiss(None if oid in (None, "none") else int(oid))


class TextPrompt(ModalScreen[str | None]):
    BINDINGS: ClassVar = [Binding("escape", "dismiss(None)", "cancelar")]

    def __init__(self, title: str, value: str = ""):
        super().__init__()
        self.title_text, self.value = title, value

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.title_text, id="dialog-title")
            yield Input(value=self.value, id="prompt-input")

    @on(Input.Submitted)
    def _submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)


# --------------------------------------------------------------------------- app


class FinanceApp(App):
    TITLE = "FinanceTracker"
    CSS = """
    #side { width: 34; padding: 0 1; }
    #mascot { height: 9; content-align: center middle; border: round $primary-darken-2; }
    #balances { margin-top: 1; }
    #main { width: 1fr; }
    #filter { margin: 0 0 1 0; }
    DataTable { height: 1fr; }
    #bills { padding: 1; }
    #dialog { width: 60; height: auto; max-height: 80%; border: thick $primary;
              background: $surface; padding: 1 2; }
    CategoryPicker, TextPrompt { align: center middle; }
    #dialog-title { margin-bottom: 1; text-style: bold; }
    OptionList { height: auto; max-height: 20; }
    """
    BINDINGS: ClassVar = [
        Binding("s", "sync", "sincronizar"),
        Binding("c", "categorize", "categorizar"),
        Binding("r", "rule", "regra"),
        Binding("slash", "focus_filter", "filtrar"),
        Binding("a", "toggle_animation", "animação"),
        Binding("f5", "refresh", "atualizar"),
        Binding("q", "quit", "sair"),
    ]

    def __init__(self, db_file: Path | str, *, animate: bool | None = None, auto_sync: bool = True):
        super().__init__()
        self.db_file = db_file
        self.conn: sqlite3.Connection = open_db(Path(db_file))
        self.animate = animations_enabled() if animate is None else animate
        self.syncing = False
        self.last_activity = time.monotonic()
        self.filter_text = ""
        self.auto_sync = auto_sync and not os.environ.get("FT_SEM_SYNC")

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            with Vertical(id="side"):
                yield Mascot(id="mascot", animate=self.animate)
                yield Static(id="balances")
            with Vertical(id="main"), TabbedContent(id="tabs"):
                with TabPane("Lançamentos", id="tab-all"):
                    yield Input(placeholder="filtrar por descrição... (/)", id="filter")
                    yield DataTable(id="table-all", cursor_type="row", zebra_stripes=True)
                with TabPane("Sem categoria", id="tab-uncat"):
                    yield DataTable(id="table-uncat", cursor_type="row", zebra_stripes=True)
                with TabPane("Faturas", id="tab-bills"), VerticalScroll():
                    yield Static(id="bills")
                with TabPane("Recorrentes", id="tab-rec"), VerticalScroll():
                    yield Static(id="recurrences")
                with TabPane("Mês", id="tab-month"), VerticalScroll():
                    yield Static(id="month")
                with TabPane("Projeção", id="tab-proj"), VerticalScroll():
                    yield Static(id="projection")
        yield Footer()

    def on_mount(self) -> None:
        for table_id in ("#table-all", "#table-uncat"):
            table = self.query_one(table_id, DataTable)
            table.add_column("#", key="id")
            table.add_column("data", key="date")
            table.add_column("valor", key="amount")
            table.add_column("descrição", key="desc")
            table.add_column("categoria", key="cat")
            table.add_column("conta", key="acc")
        self.refresh_all()
        self.set_interval(5, self._check_idle)
        if self.auto_sync and self._sync_is_stale():
            self.action_sync()

    def _sync_is_stale(self) -> bool:
        row = self.conn.execute(
            "SELECT COUNT(*), MIN(COALESCE(last_sync_at, '')) FROM pluggy_items"
        ).fetchone()
        if not row[0]:
            return False
        if not row[1]:
            return True
        last = datetime.fromisoformat(row[1])
        if last.tzinfo is None:  # datetime('now') do SQLite é UTC sem fuso
            last = last.replace(tzinfo=UTC)
        hours = int(config.get("tui.sync_horas"))
        return datetime.now(UTC) - last > timedelta(hours=hours)

    # ------------------------------------------------------------------ dados

    def refresh_all(self) -> None:
        recurrences.match(self.conn)  # lançamentos manuais também quitam recorrências
        self._fill_table("#table-all", search=self.filter_text or None)
        self._fill_table("#table-uncat", uncategorized=True)
        self._render_balances()
        self._render_bills()
        self._render_recurrences()
        self._render_month()
        self._render_projection()
        self.update_mood()

    def _fill_table(self, table_id: str, **filters) -> None:
        table = self.query_one(table_id, DataTable)
        table.clear()
        for t in ledger.list_transactions(self.conn, limit=ROW_LIMIT, **filters):
            desc = t.description if t.status == "posted" else f"{t.description} ⏳"
            has_suffix = installments.base_description(t.description) != t.description
            if t.installment_total and t.installment_total > 1 and not has_suffix:
                desc = f"{desc} {t.installment_n}/{t.installment_total}"
            marks = ("⇄ " if t.transfer_id else "") + ("↻ " if t.recurrence_id else "")
            table.add_row(
                Text(str(t.id), style="dim"),
                t.date.strftime("%d/%m/%y"),
                Text(
                    format_brl(t.amount_cents),
                    style="green" if t.amount_cents > 0 else "red",
                    justify="right",
                ),
                Text.assemble((marks, "cyan"), desc[:60]),
                t.category_name or Text("—", style="dim"),
                Text(t.account_name, style="dim"),
                key=str(t.id),
            )
        if table_id == "#table-uncat":
            tabs = self.query_one("#tabs", TabbedContent)
            tabs.get_tab("tab-uncat").label = f"Sem categoria ({table.row_count})"

    def _render_balances(self) -> None:
        """Painel lateral: dinheiro em conta, faturas do cartão e limite de gasto do mês."""
        text = Text()
        balances = ledger.account_balances(self.conn)
        if not balances:
            text.append("Nenhuma conta ainda.\n", style="dim")
            text.append("ft conta criar ... ou\nft pluggy adicionar ...", style="dim")
            self.query_one("#balances", Static).update(text)
            return
        width = 32

        def row(label: str, cents: int, *, style: str = "", money: Text | None = None) -> None:
            amount = money or _money_text(cents)
            text.append(_pad(label, width - len(amount.plain) - 1) + NBSP, style=style)
            text.append_text(amount)
            text.append("\n")

        liquid = [(a, c) for a, c in balances if a.kind in projection.LIQUID_KINDS]
        text.append("Em conta\n", style="bold")
        for account, cents in liquid:
            row(account.name, cents)
        if len(liquid) > 1:
            row("total", sum(c for _, c in liquid), style="bold")
        if not liquid:
            text.append(_sep("nenhuma conta corrente") + "\n", style="dim")

        for card in (a for a, _ in balances if a.kind == "credit_card"):
            o = projection.card_overview(self.conn, card)
            text.append("\n" + _sep(card.name) + "\n", style="bold")
            if o.closed_cents:
                due = o.closed_due.strftime("%d/%m") if o.closed_due else ""
                row(f"fechada, vence {due}", 0, money=Text(format_brl(o.closed_cents), "yellow"))
            due = f" {o.current_due.strftime('%d/%m')}" if o.current_due else ""
            row(f"fatura atual{due}", 0, money=Text(format_brl(o.current_cents), "red"))
            row("próximas faturas", 0, money=Text(format_brl(o.future_cents), "dim"))

        text.append("\n")
        lim = spending.compute(self.conn)
        if lim is None:
            text.append("Limite do mês\n", style="bold")
            text.append(_sep("defina: ft orcamento limite 3000"), style="dim")
        else:
            cycle = f"{lim.start.strftime('%d/%m')} a {lim.last_day.strftime('%d/%m')}"
            text.append(_sep(f"Limite {cycle}") + "\n", style="bold")
            pct = lim.used_pct
            color = "green" if pct < 80 else "yellow" if pct <= 100 else "red"
            bar_w = width - 6
            filled = min(bar_w, round(pct / 100 * bar_w))
            text.append("█" * filled, style=color)
            text.append("░" * (bar_w - filled), style="dim")
            text.append(f"{pct:>5.0f}%\n", style=color)
            text.append(
                _sep(f"{format_brl(lim.spent_cents)} de {format_brl(lim.limit_cents)}") + "\n"
            )
            row(
                "  fatura atual",
                0,
                style="dim",
                money=Text(format_brl(lim.card_bill_cents), "dim"),
            )
            row(
                "  a pagar (transf.)",
                0,
                style="dim",
                money=Text(format_brl(lim.direct_open_cents), "yellow"),
            )
            if lim.remaining_cents >= 0:
                row("resta", lim.remaining_cents)
            else:
                row("passou", lim.remaining_cents, style="bold red")
            if lim.forecast_cents:
                row(
                    f"previsto em {lim.last_day.strftime('%d/%m')}",
                    0,
                    style="cyan",
                    money=Text(f"≈{format_brl(lim.projected_cents)}", "cyan"),
                )
            text.append("\n" + _sep("Avulsos da conta (fora)") + "\n", style="dim")
            row("  saíram", 0, style="dim", money=Text(format_brl(lim.sporadic_out_cents), "dim"))
            row("  entraram", 0, style="dim", money=Text(format_brl(lim.sporadic_in_cents), "dim"))
        self.query_one("#balances", Static).update(text)

    def _render_bills(self) -> None:
        text = Text()
        forecasts = installments.bill_forecasts(self.conn)
        cards = [a for a in ledger.list_accounts(self.conn) if a.kind == "credit_card"]
        if not cards:
            text.append("Nenhum cartão cadastrado.", style="dim")
        for card in cards:
            self._render_outlook(text, card)
        for card in cards:
            pending = self.conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM transactions "
                "WHERE account_id = ? AND status = 'pending'",
                (card.id,),
            ).fetchone()
            text.append(f"{card.name}\n", style="bold")
            if card.closing_day:
                text.append(
                    f"fecha dia {card.closing_day} · vence dia {card.due_day}\n", style="dim"
                )
            text.append("fatura aberta: ")
            text.append(format_brl(-pending[1]), style="bold")
            text.append(f"  ({pending[0]} pendente(s))\n\n", style="dim")
            for b in self.conn.execute(
                "SELECT * FROM card_bills WHERE account_id = ? ORDER BY due_date DESC LIMIT 6",
                (card.id,),
            ):
                due = date.fromisoformat(b["due_date"]).strftime("%d/%m/%Y")
                text.append(f"  venc. {due}  {format_brl(b['total_cents']):>14}")
                if b["charges_cents"]:
                    text.append(f"  encargos {format_brl(b['charges_cents'])}", style="yellow")
                text.append("\n")
            upcoming = [f for f in forecasts if f.account_id == card.id]
            if upcoming:
                text.append("  próximas faturas (compras + parcelas)\n", style="bold")
                for f in upcoming:
                    text.append(f"  venc. {f.due_date.strftime('%d/%m/%Y')}  ")
                    text.append(f"{format_brl(f.total_cents):>14}", style="bold")
                    text.append(
                        f"  {f.pending + f.posted} compra(s), {f.installments} parcela(s)\n",
                        style="dim",
                    )
            text.append("\n")
        self.query_one("#bills", Static).update(text)

    def _render_outlook(self, text: Text, card: ledger.Account) -> None:
        """Fatura atual → saldo depois de pagar (o mesmo cálculo de `ft fatura`)."""
        o = projection.bill_outlook(self.conn, card)
        if o is None:
            return
        days = (o.due - date.today()).days
        text.append(_sep(f"{card.name}: fatura atual"), style="bold")
        text.append(_sep(f"  vence {o.due.strftime('%d/%m')} (em {days} d)\n"), style="dim")

        def line(label: str, cents: int, *, style: str = "", money_style: str | None = None):
            text.append(_pad(label, 40), style=style)
            color = money_style or ("green" if cents > 0 else "red" if cents < 0 else "dim")
            text.append(_pad(format_brl(cents), 16, right=True) + "\n", style=color)

        line("fatura hoje", o.current_cents, money_style="")
        if o.estimated_cents:
            line(
                "+ gastos estimados até o fechamento",
                o.estimated_cents,
                style="dim",
                money_style="dim",
            )
            line("fatura prevista", o.total_cents, style="bold", money_style="bold")
        line("disponível hoje", o.opening_cents)
        if o.incomes_cents:
            line("+ recebimentos até o vencimento", o.incomes_cents)
        if o.fixed_cents:
            line("- gastos fixos até o vencimento", -o.fixed_cents)
        if o.other_bills_cents:
            line("- outras faturas antes", -o.other_bills_cents)
        if o.variable_cents:
            line("- gastos variáveis estimados", -o.variable_cents, style="dim")
        line("saldo antes de pagar", o.before_cents, style="bold")
        line("saldo depois de pagar", o.after_cents, style="bold")
        if o.after_cents < 0:
            text.append(
                _sep(f"faltam {format_brl(-o.after_cents)} para pagar a fatura inteira") + "\n",
                style="bold red",
            )
        text.append("\n")

    def _render_recurrences(self) -> None:
        text = Text()
        recs = recurrences.list_all(self.conn)
        if not recs:
            text.append(
                "Nenhuma recorrência.\nft recorrente sugerir  (procura padrões no histórico)\n"
                "ft recorrente criar Aluguel 1500 --dia 5",
                style="dim",
            )
        today = date.today()
        for rec in recs:
            st = recurrences.status(self.conn, rec, today=today)
            text.append(
                _pad(format_brl(rec.amount_cents), 14, right=True),
                style="green" if rec.amount_cents > 0 else "red",
            )
            text.append(NBSP * 2 + _pad(rec.description, 24), style="bold")
            text.append(f"  {rec.frequency_label}, dia {rec.day}", style="dim")
            if st.overdue:
                text.append(f"  atrasado desde {st.overdue[0].strftime('%d/%m')}", style="red")
            elif st.next_due:
                days = (st.next_due - today).days
                style = "yellow" if days <= 3 else "dim"
                text.append(f"  próximo {st.next_due.strftime('%d/%m')} ({days} d)", style=style)
            text.append("\n")
        self.query_one("#recurrences", Static).update(text)

    def _render_month(self) -> None:
        month = date.today().strftime("%Y-%m")
        s = budget.summary(self.conn, month)
        text = Text()
        text.append(f"{month[5:]}/{month[:4]}", style="bold")
        for label, cents in (
            ("receitas", s.income_cents),
            ("despesas", -s.expense_cents),
            ("saldo do mês", s.net_cents),
        ):
            text.append(_sep(f"   {label} "))
            text.append_text(_money_text(cents))
        text.append("\n\n")
        for ln in s.lines:
            if ln.kind == "income":
                continue
            text.append(_pad(ln.name, 22), style="dim" if ln.category_id is None else "")
            text.append(_pad(format_brl(ln.total_cents), 14, right=True))
            if ln.budget_cents:
                pct = ln.used_pct or 0
                color = "green" if pct < 80 else "yellow" if pct <= 100 else "red"
                filled = min(20, round(pct / 5))
                text.append(NBSP * 2 + "█" * filled, style=color)
                text.append("░" * (20 - filled), style="dim")
                text.append(_sep(f" {pct:.0f}% de {format_brl(ln.budget_cents)}"), style=color)
            text.append("\n")
        if s.transfers_cents:
            moved = format_brl(s.transfers_cents)
            text.append(_sep(f"\ntransferências entre contas, fora do gasto: {moved}"), style="dim")
            text.append("\n")
        gs = goals.list_all(self.conn)
        if gs:
            text.append("\nMetas\n", style="bold")
            for g in gs:
                pr = goals.progress(self.conn, g)
                filled = min(20, round(pr.pct / 5))
                text.append(_pad(g.name, 22))
                text.append(_pad(format_brl(pr.saved_cents), 14, right=True))
                text.append(NBSP * 2 + "█" * filled, style="green" if pr.done else "cyan")
                text.append("░" * (20 - filled), style="dim")
                text.append(_sep(f" {pr.pct:.0f}% de {format_brl(g.target_cents)}"))
                details = []
                if g.deadline:
                    details.append(f"prazo {g.deadline.strftime('%m/%Y')}")
                if pr.monthly_needed_cents:
                    details.append(f"guardar {format_brl(pr.monthly_needed_cents)}/mês")
                if pr.done:
                    details.append("concluída ✔")
                if details:
                    text.append("\n" + _sep("  " + " · ".join(details)), style="dim")
                text.append("\n")
        self.query_one("#month", Static).update(text)

    def _render_projection(self) -> None:
        days = int(config.get("projecao.dias"))
        p = projection.project(self.conn, days=days)
        text = Text()
        text.append(_sep("Disponível hoje "), style="bold")
        text.append_text(_money_text(p.opening_cents))
        text.append(_sep(f"   em {days} dias "))
        text.append_text(_money_text(p.closing_cents))
        text.append("\n\n")
        values = [b for _, b in p.balances]
        width = max(20, min(91, (self.query_one("#projection").size.width or 62) - 2))
        color = "red" if p.first_negative else "green"
        text.append(projection.sparkline(values, width=width), style=color)
        low_day, low = p.lowest
        low_txt = f"menor saldo {format_brl(low)} em {low_day.strftime('%d/%m')}"
        text.append("\n" + _sep(low_txt), style="dim")
        if p.first_negative:
            neg = f"fica negativo a partir de {p.first_negative.strftime('%d/%m')}"
            text.append("\n" + _sep(neg), style="bold red")
        text.append("\n\n")
        running = dict(p.balances)
        for e in p.events:
            text.append(e.date.strftime("%d/%m"))
            text.append(
                _pad(format_brl(e.amount_cents), 16, right=True),
                style="green" if e.amount_cents > 0 else "red",
            )
            text.append(NBSP * 2 + _pad(e.description, 38))
            text.append(_pad(format_brl(running[e.date]), 14, right=True), style="dim")
            text.append("\n")
        if not p.events:
            text.append("Sem eventos: cadastre recorrências (ft recorrente sugerir).", style="dim")
        self.query_one("#projection", Static).update(text)

    def update_mood(self, *, idle: bool = False) -> None:
        mood = mood_for(snapshot(self.conn), syncing=self.syncing, idle=idle)
        self.query_one(Mascot).set_mood(mood)

    def _check_idle(self) -> None:
        if not self.syncing and time.monotonic() - self.last_activity > IDLE_SECONDS:
            self.update_mood(idle=True)

    def on_key(self) -> None:
        was_idle = time.monotonic() - self.last_activity > IDLE_SECONDS
        self.last_activity = time.monotonic()
        if was_idle:
            self.update_mood()

    def _selected_tx(self) -> ledger.Transaction | None:
        tabs = self.query_one("#tabs", TabbedContent)
        table_id = "#table-uncat" if tabs.active == "tab-uncat" else "#table-all"
        table = self.query_one(table_id, DataTable)
        if tabs.active not in ("tab-all", "tab-uncat") or table.row_count == 0:
            self.notify("Selecione um lançamento numa das tabelas.", severity="warning")
            return None
        row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
        return ledger.get_transaction(self.conn, int(row_key.value))

    # ------------------------------------------------------------------ ações

    @on(Input.Changed, "#filter")
    def _filter_changed(self, event: Input.Changed) -> None:
        self.filter_text = event.value.strip()
        self._fill_table("#table-all", search=self.filter_text or None)

    def action_focus_filter(self) -> None:
        self.query_one("#tabs", TabbedContent).active = "tab-all"
        self.query_one("#filter", Input).focus()

    def action_toggle_animation(self) -> None:
        mascot = self.query_one(Mascot)
        mascot.animate = not mascot.animate
        self.notify("animação " + ("ligada" if mascot.animate else "desligada"))

    def action_refresh(self) -> None:
        self.refresh_all()

    def action_categorize(self) -> None:
        tx = self._selected_tx()
        if tx is None:
            return

        def done(category_id: int | None) -> None:
            category = None if category_id is None else self._category(category_id)
            ledger.update_transaction(self.conn, tx.id, category=category)
            self.notify(f"#{tx.id} → {category.name if category else 'sem categoria'}")
            self.refresh_all()

        self.push_screen(
            CategoryPicker(
                ledger.list_categories(self.conn), f"Categoria de: {tx.description[:45]}"
            ),
            done,
        )

    def action_rule(self) -> None:
        tx = self._selected_tx()
        if tx is None:
            return

        def got_pattern(pattern: str | None) -> None:
            if not pattern:
                return

            def got_category(category_id: int | None) -> None:
                if category_id is None:
                    return
                try:
                    rules.create_rule(self.conn, pattern, category_id)
                except rules.RuleError as exc:
                    self.notify(str(exc), severity="error")
                    return
                changed = rules.apply_rules(self.conn, only_uncategorized=True)
                self.notify(f"regra '{pattern}' criada; {changed} lançamento(s) categorizado(s)")
                self.refresh_all()

            self.push_screen(
                CategoryPicker(ledger.list_categories(self.conn), f"Regra '{pattern}' →"),
                got_category,
            )

        self.push_screen(
            TextPrompt("Texto que a descrição deve conter (Enter confirma):", tx.description),
            got_pattern,
        )

    def _category(self, category_id: int) -> ledger.Category:
        return next(c for c in ledger.list_categories(self.conn) if c.id == category_id)

    def action_sync(self) -> None:
        if self.syncing:
            return
        has_items = self.conn.execute("SELECT EXISTS (SELECT 1 FROM pluggy_items)").fetchone()[0]
        if not has_items:
            self.notify("Nenhuma conexão: use ft pluggy adicionar ITEM_ID", severity="warning")
            return
        self.syncing = True
        self.update_mood()
        self.notify("⛏ sincronizando com o banco...")
        self._run_sync()

    @work(thread=True, exclusive=True)
    def _run_sync(self) -> None:
        from .pluggy import PluggyClient, PluggyError, sync_all

        conn = connect(self.db_file)  # conexão própria: sqlite3 não é compartilhável entre threads
        try:
            with PluggyClient.from_credentials() as client:
                report = sync_all(conn, client)
            parts = []
            for item in report.items:
                if item.error:
                    parts.append(f"{item.label or 'conexão'}: erro")
                else:
                    new = sum(a.inserted for a in item.accounts)
                    upd = sum(a.updated for a in item.accounts)
                    parts.append(f"{item.label or 'conexão'}: {new} novo(s), {upd} atualizado(s)")
            message, severity = "; ".join(parts), ("information" if report.ok else "error")
            if report.reconcile and report.reconcile.planned:
                names = ", ".join(p.description for p in report.reconcile.planned)
                message += f"\n✔ planejado realizado: {names}"
        except PluggyError as exc:
            message, severity = str(exc), "error"
        finally:
            conn.close()
        self.call_from_thread(self._sync_done, message, severity)

    def _sync_done(self, message: str, severity: str) -> None:
        self.syncing = False
        self.notify(message, severity=severity, timeout=8)
        fresh = recurrences.new_suggestions(self.conn)
        if fresh:
            names = ", ".join(s.description for s in fresh[:3])
            self.notify(
                f"↻ {len(fresh)} possível(is) recorrência(s) nova(s): {names}. "
                "Revise com ft recorrente sugerir.",
                timeout=12,
            )
            recurrences.mark_announced(self.conn, fresh)
        self.refresh_all()


def run(db_file: Path | str, *, auto_sync: bool = True) -> None:
    FinanceApp(db_file, auto_sync=auto_sync).run()
