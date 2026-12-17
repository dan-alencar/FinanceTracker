"""Comandos `ft`. Toda a lógica fica em `ledger`; aqui só há parsing e apresentação."""

from __future__ import annotations

import functools
import os
import sqlite3
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import (
    backup,
    budget,
    config,
    goals,
    importing,
    installments,
    investments,
    ledger,
    planned,
    pluggy,
    projection,
    recurrences,
    rules,
    spending,
    transfers,
)
from .config import db_path
from .dates import DateError, format_date, parse_date
from .money import MoneyError, format_brl, parse_brl
from .reconcile import ReconcileReport, reconcile

app = typer.Typer(
    help="FinanceTracker: suas finanças no terminal.",
    no_args_is_help=False,
    add_completion=False,
    rich_markup_mode="rich",
)
conta_app = typer.Typer(
    help="Gerenciar contas (corrente, poupança, cartão, investimento, dinheiro)."
)
categoria_app = typer.Typer(help="Gerenciar categorias.")
regra_app = typer.Typer(help="Regras de categorização automática.")
pluggy_app = typer.Typer(help="Conexões com bancos via Open Finance (Meu Pluggy).")
recorrente_app = typer.Typer(help="Contas fixas, assinaturas e salário (recorrências).")
orcamento_app = typer.Typer(
    help="Limite mensal de gasto por categoria.", invoke_without_command=True
)
meta_app = typer.Typer(help="Metas de economia.")
planejado_app = typer.Typer(
    help="Gastos e entradas pontuais planejados (entram na projeção).",
    invoke_without_command=True,
)
invest_app = typer.Typer(help="Investimentos: valor atual e rendimento.")
backup_app = typer.Typer(
    help="Backups do banco (automáticos 1x/dia e antes de atualizar).",
    invoke_without_command=True,
)
config_app = typer.Typer(
    help="Configuração (~/.config/financetracker/config.toml).", invoke_without_command=True
)
app.add_typer(conta_app, name="conta")
app.add_typer(categoria_app, name="categoria")
app.add_typer(regra_app, name="regra")
app.add_typer(pluggy_app, name="pluggy")
app.add_typer(recorrente_app, name="recorrente")
app.add_typer(orcamento_app, name="orcamento")
app.add_typer(meta_app, name="meta")
app.add_typer(planejado_app, name="planejado")
app.add_typer(invest_app, name="investimento")
app.add_typer(backup_app, name="backup")
app.add_typer(config_app, name="config")

console = Console()
err_console = Console(stderr=True)


def _conn() -> sqlite3.Connection:
    return backup.open_db(db_path())


def handle_errors(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (
            ledger.LedgerError,
            MoneyError,
            DateError,
            rules.RuleError,
            importing.ImportError_,
            pluggy.PluggyError,
            recurrences.RecurrenceError,
            planned.PlannedError,
            budget.BudgetError,
            goals.GoalError,
            investments.InvestmentError,
            backup.BackupError,
            config.ConfigError,
        ) as exc:
            err_console.print(f"[bold red]✘[/] {exc}")
            raise typer.Exit(1) from None

    return wrapper


def _confirm(question: str) -> bool:
    """Confirmação em português: aceita s/sim (e y/yes); qualquer outra coisa é não."""
    answer = typer.prompt(f"{question} [s/N]", default="n", show_default=False)
    return answer.strip().lower() in {"s", "sim", "y", "yes"}


def _money(cents: int, *, signed: bool = False) -> str:
    color = "green" if cents > 0 else "red" if cents < 0 else "dim"
    return f"[{color}]{format_brl(cents, signed=signed)}[/]"


# --------------------------------------------------------------------------- raiz


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("financetracker")
    except PackageNotFoundError:
        return "dev"


def _print_version(value: bool) -> None:
    if value:
        console.print(f"financetracker {_version()}")
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    versao: Annotated[
        bool,
        typer.Option(
            "--version", "-V", callback=_print_version, is_eager=True, help="Mostra a versão."
        ),
    ] = False,
) -> None:
    """Sem subcomando: abre a interface (TUI) no terminal; fora de um terminal, mostra o saldo."""
    if ctx.invoked_subcommand is None:
        if sys.stdout.isatty() and sys.stdin.isatty():
            tui(sem_sync=False)
            return
        saldo()
        _consent_warnings(_conn())
        console.print("\n[dim]Use [bold]ft --help[/] para ver os comandos.[/]")


@app.command()
@handle_errors
def tui(
    sem_sync: Annotated[
        bool, typer.Option("--sem-sync", help="Não sincroniza com o banco ao abrir.")
    ] = False,
) -> None:
    """Abre a interface interativa (também abre com `ft` sem argumentos)."""
    from .tui import run

    run(db_path(), auto_sync=not sem_sync)


@app.command()
@handle_errors
def init() -> None:
    """Cria (ou atualiza) o banco de dados local."""
    conn = _conn()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    console.print(f"[green]✔[/] banco pronto em [bold]{db_path()}[/] (schema v{version})")
    if not ledger.list_accounts(conn):
        console.print(
            'Próximo passo: [bold]ft conta criar "Nubank" --tipo corrente --saldo 0,00[/]'
        )


# --------------------------------------------------------------------------- contas


@conta_app.command("criar")
@handle_errors
def conta_criar(
    nome: Annotated[str, typer.Argument(help="Nome da conta, ex.: 'Nubank' ou 'Cartão BB'.")],
    tipo: Annotated[
        str, typer.Option("--tipo", "-t", help="corrente, poupanca, cartao, investimento, dinheiro")
    ] = "corrente",
    instituicao: Annotated[
        str | None, typer.Option("--instituicao", "-i", help="Banco/instituição.")
    ] = None,
    saldo: Annotated[
        str,
        typer.Option("--saldo", "-s", help="Saldo inicial (cartão: fatura em aberto, negativo)."),
    ] = "0",
    fechamento: Annotated[
        int | None, typer.Option(help="Cartão: dia de fechamento da fatura.")
    ] = None,
    vencimento: Annotated[
        int | None, typer.Option(help="Cartão: dia de vencimento da fatura.")
    ] = None,
) -> None:
    """Cria uma conta."""
    conn = _conn()
    account = ledger.create_account(
        conn,
        nome,
        tipo,
        institution=instituicao,
        opening_balance_cents=parse_brl(saldo),
        closing_day=fechamento,
        due_day=vencimento,
    )
    console.print(
        f"[green]✔[/] conta [bold]{account.name}[/] ({account.kind_label}) criada, id {account.id}"
    )
    if ledger.get_setting(conn, ledger.DEFAULT_ACCOUNT_KEY) == str(account.id):
        console.print("  [dim]definida como conta padrão para novos lançamentos[/]")


@conta_app.command("ls")
@handle_errors
def conta_ls(
    todas: Annotated[bool, typer.Option("--todas", help="Inclui contas arquivadas.")] = False,
) -> None:
    """Lista as contas."""
    conn = _conn()
    default = ledger.get_setting(conn, ledger.DEFAULT_ACCOUNT_KEY)
    table = Table(box=None, header_style="bold")
    for col in ("id", "conta", "tipo", "instituição", "cartão (fech./venc.)", ""):
        table.add_column(col)
    for a in ledger.list_accounts(conn, include_archived=todas):
        card = f"{a.closing_day or '-'} / {a.due_day or '-'}" if a.kind == "credit_card" else ""
        mark = (
            "[cyan]padrão[/]"
            if str(a.id) == default
            else ("[dim]arquivada[/]" if a.archived else "")
        )
        table.add_row(str(a.id), a.name, a.kind_label, a.institution or "", card, mark)
    console.print(table)


@conta_app.command("renomear")
@handle_errors
def conta_renomear(
    conta: Annotated[str, typer.Argument(help="Nome ou id atual.")],
    novo_nome: Annotated[str, typer.Argument(help="Novo nome.")],
) -> None:
    """Renomeia uma conta."""
    account = ledger.rename_account(_conn(), conta, novo_nome)
    console.print(f"[green]✔[/] conta {account.id} agora se chama [bold]{account.name}[/]")


@conta_app.command("padrao")
@handle_errors
def conta_padrao(conta: Annotated[str, typer.Argument(help="Nome ou id da conta.")]) -> None:
    """Define a conta padrão dos lançamentos."""
    account = ledger.set_default_account(_conn(), conta)
    console.print(f"[green]✔[/] conta padrão: [bold]{account.name}[/]")


# --------------------------------------------------------------------------- categorias


@categoria_app.command("ls")
@handle_errors
def categoria_ls() -> None:
    """Lista as categorias."""
    conn = _conn()
    for kind, title in ledger.CATEGORY_KIND_LABELS.items():
        names = ", ".join(c.name for c in ledger.list_categories(conn, kind))
        console.print(f"[bold]{title}:[/] {names}")


@categoria_app.command("criar")
@handle_errors
def categoria_criar(
    nome: str,
    receita: Annotated[bool, typer.Option("--receita", "-r", help="Categoria de receita.")] = False,
    transferencia: Annotated[
        bool, typer.Option("--transferencia", help="Movimento entre contas (não é gasto).")
    ] = False,
) -> None:
    """Cria uma categoria de despesa (padrão), receita ou transferência."""
    kind = "transfer" if transferencia else "income" if receita else "expense"
    cat = ledger.create_category(_conn(), nome, kind)
    console.print(f"[green]✔[/] categoria [bold]{cat.name}[/] criada")


# --------------------------------------------------------------------------- lançamentos


def _signed_amount(valor: str, *, receita: bool, category: ledger.Category | None) -> int:
    """'+' ou --receita ou categoria de receita => entrada; caso contrário, saída."""
    cents = parse_brl(valor)
    if valor.strip().startswith(("+", "-")):
        return cents
    is_income = receita or (category is not None and category.kind == "income")
    return abs(cents) if is_income else -abs(cents)


@app.command()
@handle_errors
def add(
    valor: Annotated[str, typer.Argument(help="Valor: 35,90 (gasto) ou +3500 (entrada).")],
    descricao: Annotated[list[str], typer.Argument(help="Descrição (pode ter espaços).")],
    categoria: Annotated[
        str | None, typer.Option("--categoria", "-c", help="Nome (ou início do nome) da categoria.")
    ] = None,
    conta: Annotated[
        str | None, typer.Option("--conta", "-a", help="Conta; padrão: a conta padrão.")
    ] = None,
    data: Annotated[
        str | None, typer.Option("--data", "-d", help="hoje, ontem, dd/mm, dd/mm/aaaa.")
    ] = None,
    receita: Annotated[
        bool, typer.Option("--receita", "-r", help="É uma entrada de dinheiro.")
    ] = False,
    nota: Annotated[str | None, typer.Option("--nota", "-n", help="Observação livre.")] = None,
) -> None:
    """Lança um gasto ou recebimento. Ex.: [bold]ft add 35,90 almoço -c alim[/]"""
    conn = _conn()
    account = ledger.find_account(conn, conta)
    category = ledger.find_category(conn, categoria) if categoria else None
    tx = ledger.add_transaction(
        conn,
        account=account,
        when=parse_date(data),
        amount_cents=_signed_amount(valor, receita=receita, category=category),
        description=" ".join(descricao),
        category=category,
        note=nota,
    )
    if recurrences.match(conn):  # pode quitar uma recorrência (aluguel pago, etc.)
        tx = ledger.get_transaction(conn, tx.id)
    console.print(
        f"[green]✔[/] #{tx.id}  {format_date(tx.date)}  {_money(tx.amount_cents, signed=True)}  "
        f"{tx.description}  [dim]{tx.category_name or 'sem categoria'} · {tx.account_name}[/]"
    )


@app.command("ls")
@handle_errors
def listar(
    conta: Annotated[str | None, typer.Option("--conta", "-a")] = None,
    categoria: Annotated[str | None, typer.Option("--categoria", "-c")] = None,
    de: Annotated[str | None, typer.Option("--de", help="Data inicial.")] = None,
    ate: Annotated[str | None, typer.Option("--ate", help="Data final.")] = None,
    busca: Annotated[str | None, typer.Option("--busca", "-b", help="Texto na descrição.")] = None,
    sem_categoria: Annotated[
        bool, typer.Option("--sem-categoria", "-s", help="Só lançamentos sem categoria.")
    ] = False,
    n: Annotated[int, typer.Option("-n", help="Máximo de linhas (0 = todas).")] = 30,
) -> None:
    """Lista lançamentos, do mais recente para o mais antigo."""
    conn = _conn()
    txs = ledger.list_transactions(
        conn,
        account=ledger.find_account(conn, conta) if conta else None,
        category=ledger.find_category(conn, categoria) if categoria else None,
        start=parse_date(de) if de else None,
        end=parse_date(ate) if ate else None,
        search=busca,
        uncategorized=sem_categoria,
        limit=n or None,
    )
    if not txs:
        console.print("[dim]nenhum lançamento encontrado[/]")
        return
    table = Table(box=None, header_style="bold")
    table.add_column("#", justify="right", style="dim")
    table.add_column("data")
    table.add_column("valor", justify="right")
    table.add_column("descrição")
    table.add_column("categoria")
    table.add_column("conta", style="dim")
    for t in txs:
        desc = t.description + (f" [dim]({t.note})[/]" if t.note else "")
        if t.transfer_id:
            desc = "[cyan]⇄[/] " + desc
        if t.recurrence_id:
            desc = "[magenta]↻[/] " + desc
        status = "" if t.status == "posted" else f" [yellow]{t.status}[/]"
        table.add_row(
            str(t.id),
            format_date(t.date),
            _money(t.amount_cents),
            desc + status,
            t.category_name or "[dim]—[/]",
            t.account_name,
        )
    console.print(table)
    total = sum(t.amount_cents for t in txs)
    console.print(f"[dim]{len(txs)} lançamento(s) · soma[/] {_money(total, signed=True)}")


@app.command()
@handle_errors
def saldo() -> None:
    """Saldo atual de cada conta e patrimônio total."""
    conn = _conn()
    balances = ledger.account_balances(conn)
    if not balances:
        console.print('Nenhuma conta ainda. Comece com [bold]ft conta criar "Nubank"[/].')
        return
    table = Table(box=None, header_style="bold")
    table.add_column("conta")
    table.add_column("tipo", style="dim")
    table.add_column("saldo", justify="right")
    for account, cents in balances:
        table.add_row(account.name, account.kind_label, _money(cents))
    console.print(table)
    total = sum(c for _, c in balances)
    console.print(f"[bold]Patrimônio:[/] {_money(total)}  [dim](em {format_date(date.today())})[/]")


@app.command()
@handle_errors
def editar(
    id: Annotated[int, typer.Argument(help="Número (#) do lançamento.")],
    valor: Annotated[
        str | None, typer.Option("--valor", "-v", help="Sem sinal mantém entrada/saída.")
    ] = None,
    descricao: Annotated[str | None, typer.Option("--descricao", "-t")] = None,
    categoria: Annotated[
        str | None, typer.Option("--categoria", "-c", help="'-' remove a categoria.")
    ] = None,
    conta: Annotated[str | None, typer.Option("--conta", "-a")] = None,
    data: Annotated[str | None, typer.Option("--data", "-d")] = None,
    nota: Annotated[str | None, typer.Option("--nota", "-n", help="'-' remove a nota.")] = None,
) -> None:
    """Edita um lançamento."""
    conn = _conn()
    current = ledger.get_transaction(conn, id)
    kwargs: dict = {}
    if valor is not None:
        cents = parse_brl(valor)
        if not valor.strip().startswith(("+", "-")):
            cents = abs(cents) if current.amount_cents > 0 else -abs(cents)
        kwargs["amount_cents"] = cents
    if descricao is not None:
        kwargs["description"] = descricao
    if categoria is not None:
        kwargs["category"] = None if categoria == "-" else ledger.find_category(conn, categoria)
    if conta is not None:
        kwargs["account"] = ledger.find_account(conn, conta)
    if data is not None:
        kwargs["when"] = parse_date(data)
    if nota is not None:
        kwargs["note"] = None if nota == "-" else nota
    if not kwargs:
        raise ledger.LedgerError("nada para alterar (veja ft editar --help)")
    tx = ledger.update_transaction(conn, id, **kwargs)
    console.print(
        f"[green]✔[/] #{tx.id}  {format_date(tx.date)}  {_money(tx.amount_cents, signed=True)}  "
        f"{tx.description}  [dim]{tx.category_name or 'sem categoria'} · {tx.account_name}[/]"
    )


@app.command()
@handle_errors
def rm(
    id: Annotated[int, typer.Argument(help="Número (#) do lançamento.")],
    sim: Annotated[bool, typer.Option("--sim", "-y", help="Não pedir confirmação.")] = False,
) -> None:
    """Apaga um lançamento."""
    conn = _conn()
    tx = ledger.get_transaction(conn, id)
    resumo = f"#{tx.id} {format_date(tx.date)} {format_brl(tx.amount_cents)} {tx.description}"
    if not sim and not _confirm(f"Apagar {resumo}?"):
        raise typer.Exit(1)
    ledger.delete_transaction(conn, id)
    console.print(f"[green]✔[/] apagado: {resumo}")


# --------------------------------------------------------------------------- importação


@app.command()
@handle_errors
def importar(
    arquivo: Annotated[Path, typer.Argument(help="Extrato .ofx ou .csv.", exists=False)],
    conta: Annotated[str | None, typer.Option("--conta", "-a", help="Conta de destino.")] = None,
    formato: Annotated[
        str, typer.Option("--formato", "-f", help="auto, " + ", ".join(importing.FORMATS))
    ] = "auto",
    simular: Annotated[
        bool, typer.Option("--simular", help="Mostra o que seria importado, sem gravar.")
    ] = False,
    inverter_sinal: Annotated[
        bool, typer.Option("--inverter-sinal", help="Para CSVs em que gasto vem positivo.")
    ] = False,
) -> None:
    """Importa um extrato (OFX do BB, CSV do Nubank ou CSV genérico), sem duplicar."""
    conn = _conn()
    account = ledger.find_account(conn, conta)
    statement = importing.read_statement(arquivo, formato, invert_sign=inverter_sinal)
    if statement.is_credit_card is not None:
        is_card_account = account.kind == "credit_card"
        if statement.is_credit_card != is_card_account:
            kind = "fatura de cartão" if statement.is_credit_card else "extrato de conta"
            err_console.print(
                f"[yellow]⚠[/] o arquivo parece ser {kind}, mas a conta "
                f"[bold]{account.name}[/] é do tipo {account.kind_label}."
            )
            if not simular and not _confirm("Importar mesmo assim?"):
                raise typer.Exit(1)
    source = "ofx" if statement.format == "ofx" else "csv"
    result = importing.import_statement(
        conn, account, statement, source=source, filename=arquivo.name, dry_run=simular
    )
    prefix = "[yellow]simulação:[/] " if simular else "[green]✔[/] "
    console.print(
        f"{prefix}{arquivo.name} ({statement.format}) → [bold]{account.name}[/]: "
        f"{result.inserted} novo(s), {result.duplicates} já existia(m)"
        + (f", {len(result.skipped)} linha(s) de saldo ignorada(s)" if result.skipped else "")
    )
    if result.inserted:
        src = result.by_category_source
        console.print(
            f"  categorizados: {src.get('rule', 0)} por regra, {src.get('provider', 0)} pelo banco"
            f" · [bold]{result.uncategorized}[/] sem categoria"
        )
        if result.uncategorized and not simular:
            console.print(
                "  [dim]revise com [bold]ft ls -s[/] e crie regras com "
                "[bold]ft regra criar TEXTO -c CATEGORIA[/][/]"
            )
    if result.inserted and not simular:
        _print_reconcile(reconcile(conn))


# --------------------------------------------------------------------------- regras

_DIRECTION_LABELS = {"any": "", "in": "entradas", "out": "saídas"}


@regra_app.command("criar")
@handle_errors
def regra_criar(
    padrao: Annotated[str, typer.Argument(help="Texto a procurar (sem diferenciar acentos).")],
    categoria: Annotated[str, typer.Option("--categoria", "-c", help="Categoria aplicada.")],
    campo: Annotated[
        str, typer.Option("--campo", help="descricao, contraparte ou mcc.")
    ] = "descricao",
    regex: Annotated[bool, typer.Option("--regex", help="Padrão é expressão regular.")] = False,
    entrada: Annotated[bool, typer.Option("--entrada", help="Só para entradas.")] = False,
    saida: Annotated[bool, typer.Option("--saida", help="Só para saídas.")] = False,
    conta: Annotated[str | None, typer.Option("--conta", "-a", help="Só nesta conta.")] = None,
    prioridade: Annotated[int, typer.Option(help="Menor vence (padrão 100).")] = 100,
    aplicar: Annotated[bool, typer.Option(help="Aplica já aos lançamentos sem categoria.")] = True,
) -> None:
    """Cria uma regra. Ex.: [bold]ft regra criar ifood -c alimentacao[/]"""
    if entrada and saida:
        raise rules.RuleError("use --entrada ou --saida, não os dois")
    conn = _conn()
    cat = ledger.find_category(conn, categoria)
    rule = rules.create_rule(
        conn,
        padrao,
        cat.id,
        field=campo,
        regex=regex,
        direction="in" if entrada else "out" if saida else "any",
        account_id=ledger.find_account(conn, conta).id if conta else None,
        priority=prioridade,
    )
    console.print(f"[green]✔[/] regra #{rule.id}: {_rule_text(rule)}")
    if aplicar:
        changed = rules.apply_rules(conn, only_uncategorized=True)
        console.print(f"  aplicada a {changed} lançamento(s) sem categoria")


def _rule_text(rule: rules.Rule) -> str:
    op = "casa com" if rule.match_type == "regex" else "contém"
    extra = [x for x in (_DIRECTION_LABELS[rule.direction],) if x]
    if rule.account_id:
        extra.append(f"conta {rule.account_id}")
    suffix = f" [dim]({', '.join(extra)})[/]" if extra else ""
    return (
        f"{rules.FIELD_LABELS[rule.field]} {op} [bold]{rule.pattern!r}[/] → "
        f"{rule.category_name}{suffix}"
    )


@regra_app.command("ls")
@handle_errors
def regra_ls() -> None:
    """Lista as regras, na ordem em que são testadas."""
    found = rules.list_rules(_conn())
    if not found:
        console.print("[dim]nenhuma regra; crie com ft regra criar TEXTO -c CATEGORIA[/]")
        return
    table = Table(box=None, header_style="bold")
    for col in ("#", "prio.", "regra", "usos"):
        table.add_column(col)
    for r in found:
        table.add_row(str(r.id), str(r.priority), _rule_text(r), str(r.hits))
    console.print(table)


@regra_app.command("rm")
@handle_errors
def regra_rm(id: Annotated[int, typer.Argument(help="Número da regra.")]) -> None:
    """Apaga uma regra (lançamentos já categorizados não mudam)."""
    rule = rules.delete_rule(_conn(), id)
    console.print(f"[green]✔[/] regra #{rule.id} apagada")


@regra_app.command("aplicar")
@handle_errors
def regra_aplicar(
    todas: Annotated[
        bool,
        typer.Option(
            "--todas", help="Recategoriza também o que regras ou o banco já categorizaram."
        ),
    ] = False,
) -> None:
    """Aplica as regras aos lançamentos (nunca altera categorias escolhidas à mão)."""
    changed = rules.apply_rules(_conn(), only_uncategorized=not todas)
    console.print(f"[green]✔[/] {changed} lançamento(s) recategorizado(s)")


# --------------------------------------------------------------------------- Pluggy


def _local_ts(iso: str | None) -> str:
    """Horário gravado em UTC (ISO) mostrado no fuso local: 17/12/2026 14:04."""
    if not iso:
        return "nunca"
    moment = datetime.fromisoformat(iso)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone().strftime("%d/%m/%Y %H:%M")


def _consent_warnings(conn: sqlite3.Connection) -> None:
    for row in pluggy.list_items(conn):
        if not row["consent_expires_at"]:
            continue
        from .pluggy.mapping import local_date

        days = (local_date(row["consent_expires_at"]) - date.today()).days
        label = row["label"] or row["item_id"][:8]
        if days < 0:
            err_console.print(
                f"[red]✘[/] consentimento de {label} expirou: reconecte em meu.pluggy.ai"
            )
        elif days <= pluggy.sync.CONSENT_WARNING_DAYS:
            err_console.print(
                f"[yellow]⚠[/] consentimento de {label} expira em {days} dia(s): "
                "renove em meu.pluggy.ai"
            )


@pluggy_app.command("adicionar")
@handle_errors
def pluggy_adicionar(
    item_id: Annotated[str, typer.Argument(help="Item ID (UUID) da conexão MeuPluggy.")],
    nome: Annotated[str | None, typer.Option("--nome", "-n", help="Apelido, ex.: Nubank.")] = None,
) -> None:
    """Cadastra uma conexão (item) do Meu Pluggy para o ft sync."""
    pluggy.add_item(_conn(), item_id, nome)
    console.print(f"[green]✔[/] conexão {nome or item_id} cadastrada. Rode [bold]ft sync[/].")


@pluggy_app.command("ls")
@handle_errors
def pluggy_ls() -> None:
    """Lista as conexões e o estado da última sincronização."""
    conn = _conn()
    rows = pluggy.list_items(conn)
    if not rows:
        console.print("[dim]nenhuma conexão; use ft pluggy adicionar ITEM_ID --nome Nubank[/]")
        return
    table = Table(box=None, header_style="bold")
    for col in ("conexão", "status", "último sync", "consentimento até", "contas"):
        table.add_column(col)
    for r in rows:
        accounts = conn.execute(
            "SELECT name FROM accounts WHERE pluggy_item_id = ?", (r["item_id"],)
        ).fetchall()
        status = r["status"] or "—"
        if r["last_sync_error"]:
            status = f"[red]erro[/] {r['last_sync_error'][:40]}"
        table.add_row(
            r["label"] or r["item_id"],
            status,
            _local_ts(r["last_sync_at"]),
            format_date(r["consent_expires_at"][:10]) if r["consent_expires_at"] else "—",
            ", ".join(a["name"] for a in accounts) or "—",
        )
    console.print(table)


@pluggy_app.command("rm")
@handle_errors
def pluggy_rm(item_id: str) -> None:
    """Remove uma conexão (as contas e lançamentos já importados ficam)."""
    from .pluggy.sync import remove_item

    remove_item(_conn(), item_id)
    console.print(f"[green]✔[/] conexão {item_id} removida")


@app.command()
@handle_errors
def sync(
    dias: Annotated[
        int | None,
        typer.Option("--dias", help="Janela em dias (padrão: 365 no 1º sync, depois incremental)."),
    ] = None,
) -> None:
    """Sincroniza as contas conectadas via Pluggy (Nubank etc.)."""
    conn = _conn()
    with (
        console.status("[bold]⛏  minerando os dados do banco...[/]"),
        pluggy.PluggyClient.from_credentials() as client,
    ):
        report = pluggy.sync_all(conn, client, days=dias)
    for item in report.items:
        title = item.label or item.item_id[:8]
        if item.error:
            err_console.print(f"[red]✘[/] {title}: {item.error}")
            continue
        since = format_date(item.date_from) if item.date_from else "?"
        console.print(f"[green]✔[/] [bold]{title}[/] [dim](desde {since})[/]")
        for a in item.accounts:
            created = " [cyan]nova conta[/]" if a.created else ""
            parts = [f"{a.inserted} novo(s)", f"{a.updated} atualizado(s)"]
            if a.removed_pending:
                parts.append(f"{a.removed_pending} pendente(s) substituído(s)")
            if a.bills:
                parts.append(f"{a.bills} fatura(s)")
            console.print(f"  {a.name} ({a.kind}){created}: " + ", ".join(parts))
            if a.uncategorized:
                console.print(
                    f'    [dim]{a.uncategorized} sem categoria → ft ls -s -a "{a.name}"[/]'
                )
            diff = a.balance_diff_cents
            if diff:
                console.print(
                    f"    [yellow]⚠[/] saldo do banco {format_brl(a.bank_balance_cents)} ≠ "
                    f"app {format_brl(a.app_balance_cents)} "
                    f"(diferença {format_brl(diff, signed=True)})"
                )
            if a.invested_cents:
                console.print(
                    f"    [dim]caixinhas/aplicação automática: {format_brl(a.invested_cents)}[/]"
                )
    if report.reconcile:
        _print_reconcile(report.reconcile)
    _announce_new_recurrences(conn)
    _consent_warnings(conn)
    if not report.ok:
        raise typer.Exit(1)


@app.command()
@handle_errors
def faturas(
    conta: Annotated[str | None, typer.Option("--conta", "-a", help="Cartão.")] = None,
    n: Annotated[int, typer.Option("-n", help="Quantas faturas fechadas mostrar.")] = 6,
) -> None:
    """Fatura aberta (compras pendentes) e últimas faturas fechadas dos cartões."""
    conn = _conn()
    cards = (
        [ledger.find_account(conn, conta)]
        if conta
        else [a for a in ledger.list_accounts(conn) if a.kind == "credit_card"]
    )
    if not cards:
        console.print("[dim]nenhum cartão cadastrado[/]")
        return
    for card in cards:
        pending = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM transactions "
            "WHERE account_id = ? AND status = 'pending'",
            (card.id,),
        ).fetchone()
        days = (
            f" · fecha dia {card.closing_day}, vence dia {card.due_day}" if card.closing_day else ""
        )
        console.print(f"[bold]{card.name}[/]{days}")
        console.print(
            f"  fatura aberta: [bold]{format_brl(-pending[1])}[/] "
            f"[dim]({pending[0]} compra(s) pendente(s))[/]"
        )
        bills = conn.execute(
            "SELECT * FROM card_bills WHERE account_id = ? ORDER BY due_date DESC LIMIT ?",
            (card.id, n),
        ).fetchall()
        if bills:
            table = Table(box=None, header_style="bold")
            for col in ("vencimento", "fechamento", "total", "encargos", "pago"):
                table.add_column(
                    col, justify="right" if col in ("total", "encargos", "pago") else "left"
                )
            for b in bills:
                charges = format_brl(b["charges_cents"]) if b["charges_cents"] else "[dim]—[/]"
                table.add_row(
                    format_date(b["due_date"]),
                    format_date(b["closing_date"]),
                    format_brl(b["total_cents"]),
                    charges,
                    format_brl(b["paid_cents"]),
                )
            console.print(table)
        upcoming = [f for f in installments.bill_forecasts(conn) if f.account_id == card.id]
        if upcoming:
            console.print(
                "  [bold]próximas faturas[/] [dim](fatura aberta + parcelas já assumidas)[/]"
            )
            table = Table(box=None, header_style="bold")
            for col in ("vencimento", "compras", "parcelas", "previsto"):
                table.add_column(col, justify="left" if col == "vencimento" else "right")
            for f in upcoming:
                table.add_row(
                    format_date(f.due_date),
                    format_brl(f.pending_cents + f.posted_cents)
                    if f.pending or f.posted
                    else "[dim]—[/]",
                    f"{format_brl(f.installments_cents)} [dim]({f.installments})[/]"
                    if f.installments
                    else "[dim]—[/]",
                    f"[bold]{format_brl(f.total_cents)}[/]",
                )
            console.print(table)


# --------------------------------------------------------------------------- M5


def _print_reconcile(r: ReconcileReport) -> None:
    if r.transfers:
        extra = f" ({r.bill_payments} pagamento(s) de fatura)" if r.bill_payments else ""
        console.print(f"[cyan]⇄[/] {r.transfers} transferência(s) entre contas vinculada(s){extra}")
    if r.recurrences:
        console.print(f"[magenta]↻[/] {r.recurrences} lançamento(s) ligados a recorrências")
    for p in r.planned:
        console.print(
            f"[green]✔[/] planejado realizado: [bold]{p.description}[/] "
            f"{_money(p.amount_cents)} [dim](errado? ft planejado desfazer {p.id})[/]"
        )
    if r.ambiguous_transfers:
        console.print(
            f"[dim]{r.ambiguous_transfers} possível(is) transferência(s) ambígua(s): "
            "vincule à mão com ft vincular ID ID[/]"
        )


@app.command()
@handle_errors
def transferir(
    valor: Annotated[str, typer.Argument(help="Valor transferido (ex.: 500 ou 1.234,56).")],
    de: Annotated[str, typer.Option("--de", help="Conta de origem.")],
    para: Annotated[str, typer.Option("--para", help="Conta de destino (cartão = pagar fatura).")],
    data: Annotated[str | None, typer.Option("--data", "-d")] = None,
    descricao: Annotated[str | None, typer.Option("--desc", help="Descrição.")] = None,
) -> None:
    """Lança uma transferência entre contas próprias (não conta como gasto)."""
    conn = _conn()
    out_tx, in_tx = transfers.transfer(
        conn,
        source=ledger.find_account(conn, de),
        target=ledger.find_account(conn, para),
        amount_cents=parse_brl(valor),
        when=parse_date(data),
        description=descricao,
    )
    console.print(
        f"[green]✔[/] [cyan]⇄[/] #{out_tx.id} {out_tx.account_name} {_money(out_tx.amount_cents)}"
        f" → #{in_tx.id} {in_tx.account_name} {_money(in_tx.amount_cents)}"
        f"  [dim]{in_tx.category_name}[/]"
    )


@app.command()
@handle_errors
def vincular(
    id1: Annotated[int, typer.Argument(help="Lançamento de saída ou entrada.")],
    id2: Annotated[int, typer.Argument(help="A outra ponta, em outra conta.")],
) -> None:
    """Marca dois lançamentos existentes como as pontas de uma transferência."""
    conn = _conn()
    transfers.link(conn, id1, id2)
    tx = ledger.get_transaction(conn, id1)
    console.print(f"[green]✔[/] [cyan]⇄[/] #{id1} e #{id2} vinculados como {tx.category_name}")


@app.command()
@handle_errors
def desvincular(tx_id: Annotated[int, typer.Argument(help="Qualquer uma das pontas.")]) -> None:
    """Desfaz uma transferência vinculada (as pontas ficam sem categoria)."""
    n = transfers.unlink(_conn(), tx_id)
    console.print(f"[green]✔[/] {n} lançamento(s) desvinculado(s); categorize-os com ft editar")


@app.command()
@handle_errors
def conciliar() -> None:
    """Vincula transferências óbvias e liga lançamentos às recorrências."""
    r = reconcile(_conn())
    if not (r.changed or r.ambiguous_transfers):
        console.print("[dim]nada novo para conciliar[/]")
    _print_reconcile(r)


@app.command()
@handle_errors
def parcelas(
    conta: Annotated[str | None, typer.Option("--conta", "-a", help="Cartão.")] = None,
) -> None:
    """Parcelas futuras de compras parceladas (já assumidas, ainda não lançadas)."""
    conn = _conn()
    account = ledger.find_account(conn, conta) if conta else None
    items = installments.future_installments(conn, account_id=account.id if account else None)
    if not items:
        console.print("[dim]nenhuma parcela futura[/]")
        return
    table = Table(box=None, header_style="bold")
    for col in ("previsto", "parcela", "valor", "descrição"):
        table.add_column(col, justify="right" if col in ("valor", "parcela") else "left")
    for f in items:
        table.add_row(
            format_date(f.date), f"{f.n}/{f.total}", _money(f.amount_cents), f.description
        )
    console.print(table)
    total = sum(f.amount_cents for f in items)
    console.print(f"[dim]{len(items)} parcela(s) · total[/] {_money(total, signed=True)}")


# --------------------------------------------------------------------------- recorrências


def _rec_category(conn: sqlite3.Connection, rec: recurrences.Recurrence) -> str:
    if not rec.category_id:
        return "[dim]—[/]"
    return next((c.name for c in ledger.list_categories(conn) if c.id == rec.category_id), "?")


@recorrente_app.command("criar")
@handle_errors
def recorrente_criar(
    descricao: Annotated[str, typer.Argument(help="Ex.: Aluguel, Netflix, Salário.")],
    valor: Annotated[str, typer.Argument(help="Valor: 1500 (saída) ou +5000 (entrada).")],
    dia: Annotated[int, typer.Option("--dia", help="Dia do mês (semanal: 0=seg ... 6=dom).")],
    frequencia: Annotated[
        str, typer.Option("--frequencia", "-f", help="mensal, semanal ou anual.")
    ] = "mensal",
    a_cada: Annotated[int, typer.Option("--a-cada", help="A cada N períodos.")] = 1,
    conta: Annotated[str | None, typer.Option("--conta", "-a")] = None,
    categoria: Annotated[str | None, typer.Option("--categoria", "-c")] = None,
    receita: Annotated[bool, typer.Option("--receita", "-r")] = False,
    inicio: Annotated[str | None, typer.Option("--inicio", help="Data inicial.")] = None,
    ate: Annotated[str | None, typer.Option("--ate", help="Data final (opcional).")] = None,
    padrao: Annotated[
        str | None,
        typer.Option(
            "--padrao", "-p", help="Trecho da descrição no extrato (padrão: a descrição)."
        ),
    ] = None,
    tolerancia: Annotated[
        int, typer.Option("--tolerancia", help="Variação aceita no valor, em %.")
    ] = 15,
) -> None:
    """Cadastra uma recorrência. Ex.: ft recorrente criar Aluguel 1500 --dia 5 -c moradia"""
    conn = _conn()
    if frequencia not in recurrences.FREQUENCIES:
        raise recurrences.RecurrenceError("frequência deve ser mensal, semanal ou anual")
    category = ledger.find_category(conn, categoria) if categoria else None
    rec = recurrences.create(
        conn,
        description=descricao,
        amount_cents=_signed_amount(valor, receita=receita, category=category),
        day=dia,
        frequency=recurrences.FREQUENCIES[frequencia],
        interval=a_cada,
        account=ledger.find_account(conn, conta) if conta else None,
        category=category,
        start=parse_date(inicio) if inicio else None,
        end=parse_date(ate) if ate else None,
        pattern=padrao,
        tolerance_pct=tolerancia,
    )
    matched = recurrences.match(conn)
    console.print(
        f"[green]✔[/] recorrência {rec.id}: [bold]{rec.description}[/] "
        f"{_money(rec.amount_cents)} {rec.frequency_label}, dia {rec.day}"
        + (f" · {matched} lançamento(s) já ligados" if matched else "")
    )


@recorrente_app.command("editar")
@handle_errors
def recorrente_editar(
    rec_id: Annotated[int, typer.Argument(help="Número da recorrência (ft recorrente ls).")],
    descricao: Annotated[str | None, typer.Option("--descricao", "-d")] = None,
    valor: Annotated[
        str | None, typer.Option("--valor", "-v", help="1500 (saída) ou +5000 (entrada).")
    ] = None,
    dia: Annotated[int | None, typer.Option("--dia")] = None,
    conta: Annotated[
        str | None, typer.Option("--conta", "-a", help="Conta ou cartão que paga; 'qualquer'.")
    ] = None,
    padrao: Annotated[
        str | None, typer.Option("--padrao", "-p", help="Trecho da descrição no extrato.")
    ] = None,
    tolerancia: Annotated[int | None, typer.Option("--tolerancia")] = None,
) -> None:
    """Ajusta uma recorrência e religa os pagamentos. Ex.: ft recorrente editar 3 -p unimed"""
    conn = _conn()
    old = recurrences.get(conn, rec_id)
    account: object = recurrences._UNSET
    if conta is not None:
        account = None if conta.strip().lower() == "qualquer" else ledger.find_account(conn, conta)
    amount = None
    if valor is not None:
        amount = abs(parse_brl(valor)) * (1 if valor.strip().startswith("+") else -1)
        if old.amount_cents > 0 and not valor.strip().startswith("-"):
            amount = abs(amount)  # receita continua receita
    rec = recurrences.update(
        conn,
        rec_id,
        description=descricao,
        amount_cents=amount,
        day=dia,
        account=account,
        pattern=padrao,
        tolerance_pct=tolerancia,
    )
    st = recurrences.status(conn, rec)
    paid = f" · último pagamento {format_date(st.last_paid)}" if st.last_paid else ""
    console.print(
        f"[green]✔[/] {rec.id}: [bold]{rec.description}[/] {_money(rec.amount_cents)} "
        f"dia {rec.day}, padrão '{rec.pattern}'{paid}"
    )


@recorrente_app.command("marcar")
@handle_errors
def recorrente_marcar(
    ids: Annotated[list[int], typer.Argument(help="Números das recorrências (ft recorrente ls).")],
    pendente: Annotated[
        bool, typer.Option("--a-pagar", help="Marca como ainda não paga neste ciclo.")
    ] = False,
    auto: Annotated[bool, typer.Option("--auto", help="Volta a decidir pelo extrato.")] = False,
) -> None:
    """Corrige se uma recorrência já foi paga no ciclo atual da fatura (só neste ciclo).

    Ex.: ft recorrente marcar 7          (paga, mesmo sem lançamento: dinheiro, por exemplo)
         ft recorrente marcar 6 --a-pagar (o Pix do começo do ciclo era do mês anterior)"""
    conn = _conn()
    status = None if auto else not pendente
    start, end = spending.mark(conn, ids, status)
    label = "automático" if status is None else "paga" if status else "a pagar"
    names = ", ".join(recurrences.get(conn, i).description for i in ids)
    console.print(
        f"[green]✔[/] {names}: {label} no ciclo "
        f"{start.strftime('%d/%m')} a {(end - timedelta(days=1)).strftime('%d/%m')}"
    )


@recorrente_app.command("ls")
@handle_errors
def recorrente_ls() -> None:
    """Recorrências com o último pagamento, o próximo vencimento e atrasos."""
    conn = _conn()
    recs = recurrences.list_all(conn)
    if not recs:
        console.print("[dim]nenhuma recorrência; tente [bold]ft recorrente sugerir[/][/]")
        return
    table = Table(box=None, header_style="bold")
    for col in ("id", "descrição", "valor", "frequência", "categoria", "último", "próximo"):
        table.add_column(col, justify="right" if col in ("id", "valor") else "left")
    for rec in recs:
        st = recurrences.status(conn, rec)
        nxt = format_date(st.next_due) if st.next_due else "[dim]—[/]"
        if st.overdue:
            nxt = f"[red]atrasado desde {format_date(st.overdue[0])}[/]"
        table.add_row(
            str(rec.id),
            rec.description,
            _money(rec.amount_cents),
            f"{rec.frequency_label}, dia {rec.day}",
            _rec_category(conn, rec),
            format_date(st.last_paid) if st.last_paid else "[dim]nunca[/]",
            nxt,
        )
    console.print(table)
    monthly = sum(r.amount_cents for r in recs if r.frequency == "monthly" and r.interval == 1)
    console.print(f"[dim]saldo mensal das recorrências:[/] {_money(monthly, signed=True)}")


@recorrente_app.command("rm")
@handle_errors
def recorrente_rm(rec_id: int) -> None:
    """Remove uma recorrência (os lançamentos ficam)."""
    rec = recurrences.delete(_conn(), rec_id)
    console.print(f"[green]✔[/] recorrência {rec.description} removida")


@recorrente_app.command("sugerir")
@handle_errors
def recorrente_sugerir(
    aceitar: Annotated[
        str | None,
        typer.Option("--aceitar", help="Números das sugestões a cadastrar: 1,3,4 ou 'todas'."),
    ] = None,
    ignorar: Annotated[
        str | None,
        typer.Option("--ignorar", help="Números das sugestões que não são recorrentes: 2,4."),
    ] = None,
    reexibir: Annotated[
        bool, typer.Option("--reexibir", help="Volta a mostrar as sugestões ignoradas.")
    ] = False,
) -> None:
    """Procura no histórico gastos e entradas que se repetem todo mês."""
    conn = _conn()
    if reexibir:
        n = recurrences.clear_ignored(conn)
        console.print(f"[green]✔[/] {n} sugestão(ões) ignorada(s) voltam a aparecer")
    found = recurrences.suggest(conn)
    if not found:
        console.print("[dim]nenhum padrão mensal novo encontrado nos últimos 6 meses[/]")
        return
    recurrences.mark_announced(conn, found)
    if aceitar and ignorar:
        raise recurrences.RecurrenceError("use --aceitar ou --ignorar, um de cada vez")
    if aceitar or ignorar:
        picks = _pick(aceitar or ignorar or "", len(found))
        chosen = [found[n - 1] for n in picks]
        if ignorar:
            recurrences.ignore(conn, chosen)
            for sug in chosen:
                console.print(f"[dim]ignorada:[/] {sug.description} {_money(sug.amount_cents)}")
            console.print("[dim]para desfazer: ft recorrente sugerir --reexibir[/]")
            return
        for sug in chosen:
            rec = recurrences.accept(conn, sug)
            console.print(f"[green]✔[/] {rec.description} {_money(rec.amount_cents)} dia {rec.day}")
        return
    accounts = {a.id: a.name for a in ledger.list_accounts(conn, include_archived=True)}
    table = Table(box=None, header_style="bold")
    for col in ("nº", "descrição", "valor típico", "dia", "meses", "conta"):
        table.add_column(
            col, justify="right" if col in ("nº", "valor típico", "dia", "meses") else "left"
        )
    for i, sug in enumerate(found, 1):
        table.add_row(
            str(i),
            sug.description,
            _money(sug.amount_cents),
            str(sug.day),
            str(sug.months),
            accounts.get(sug.account_id, "?"),
        )
    console.print(table)
    console.print(
        "[dim]cadastre com [bold]ft recorrente sugerir --aceitar 1,3[/] (ou 'todas'); "
        "descarte com [bold]--ignorar 2[/][/]"
    )


def _pick(text: str, total: int) -> list[int]:
    if text.strip().lower() == "todas":
        return list(range(1, total + 1))
    try:
        picks = [int(x) for x in text.replace(" ", "").split(",") if x]
    except ValueError:
        raise recurrences.RecurrenceError("use números separados por vírgula") from None
    for n in picks:
        if not 1 <= n <= total:
            raise recurrences.RecurrenceError(f"sugestão {n} não existe")
    return picks


def _announce_new_recurrences(conn: sqlite3.Connection) -> None:
    """Depois do sync: avisa (uma vez) padrões mensais novos, sem cadastrar nada."""
    fresh = recurrences.new_suggestions(conn)
    if not fresh:
        return
    names = ", ".join(f"{s.description} ({_money(s.amount_cents)})" for s in fresh[:3])
    more = f" e mais {len(fresh) - 3}" if len(fresh) > 3 else ""
    console.print(
        f"[magenta]↻[/] {len(fresh)} possível(is) recorrência(s) nova(s): {names}{more}"
        " → [bold]ft recorrente sugerir[/]"
    )
    recurrences.mark_announced(conn, fresh)


# --------------------------------------------------------------------------- M6


def _bar(pct: float, width: int = 20, *, progress: bool = False) -> str:
    """Barra de uso (verde → amarelo → vermelho) ou de progresso (ciano → verde ao completar)."""
    filled = min(width, round(pct / 100 * width))
    if progress:
        color = "green" if pct >= 100 else "cyan"
    else:
        color = "green" if pct < 80 else "yellow" if pct <= 100 else "red"
    return f"[{color}]{'█' * filled}[/][dim]{'░' * (width - filled)}[/]"


def _month_label(month: str) -> str:
    return f"{month[5:]}/{month[:4]}"


@app.command()
@handle_errors
def resumo(
    mes: Annotated[
        str | None, typer.Option("--mes", "-m", help="12/2026, 2026-12, 12 ou 'passado'.")
    ] = None,
    meses: Annotated[
        int, typer.Option("--meses", help="Comparar os últimos N meses (receitas x despesas).")
    ] = 0,
) -> None:
    """Receitas, despesas por categoria e orçamento do mês (transferências não contam)."""
    conn = _conn()
    if meses:
        table = Table(box=None, header_style="bold")
        for col in ("mês", "receitas", "despesas", "saldo do mês"):
            table.add_column(col, justify="left" if col == "mês" else "right")
        for m in budget.history(conn, meses):
            table.add_row(
                _month_label(m.month),
                _money(m.income_cents),
                _money(-m.expense_cents),
                _money(m.net_cents, signed=True),
            )
        console.print(table)
        return
    month = budget.parse_month(mes)
    s = budget.summary(conn, month)
    console.print(
        f"[bold]{_month_label(month)}[/]  receitas {_money(s.income_cents)} · "
        f"despesas {_money(-s.expense_cents)} · saldo {_money(s.net_cents, signed=True)}"
        f"  [dim](transferências fora: {format_brl(s.transfers_cents)})[/]"
    )
    table = Table(box=None, header_style="bold")
    for col in ("categoria", "valor", "%", "orçamento", ""):
        table.add_column(col, justify="right" if col in ("valor", "%") else "left")
    for ln in s.lines:
        if ln.kind == "income":
            continue
        share = 100 * ln.total_cents / s.expense_cents if s.expense_cents else 0
        budget_txt, bar = "", ""
        if ln.budget_cents:
            budget_txt = f"{format_brl(ln.budget_cents)}"
            bar = _bar(ln.used_pct or 0) + f" {ln.used_pct:.0f}%"
        name = f"[dim]{ln.name}[/]" if ln.category_id is None else ln.name
        table.add_row(name, format_brl(ln.total_cents), f"{share:.0f}%", budget_txt, bar)
    console.print(table)
    incomes = [ln for ln in s.lines if ln.kind == "income"]
    if incomes:
        console.print(
            "[dim]receitas:[/] "
            + " · ".join(f"{ln.name} {format_brl(ln.total_cents)}" for ln in incomes)
        )
    for ln in s.over_budget:
        console.print(
            f"[red]✘[/] {ln.name} estourou o orçamento em "
            f"{format_brl(ln.total_cents - (ln.budget_cents or 0))}"
        )


@orcamento_app.callback()
def orcamento_root(ctx: typer.Context) -> None:
    """Sem subcomando: mostra o orçamento do mês atual."""
    if ctx.invoked_subcommand is None:
        orcamento_ls(None)


@orcamento_app.command("ls")
@handle_errors
def orcamento_ls(
    mes: Annotated[str | None, typer.Option("--mes", "-m")] = None,
) -> None:
    """Gasto x limite de cada categoria com orçamento."""
    conn = _conn()
    month = budget.parse_month(mes)
    s = budget.summary(conn, month)
    lines = [ln for ln in s.lines if ln.budget_cents]
    if not lines:
        console.print("[dim]nenhum orçamento; ex.: ft orcamento definir alimentação 800[/]")
        return
    today = date.today()
    start, end = budget.month_bounds(month)
    elapsed = 100 * ((today - start).days + 1) / (end - start).days if start <= today < end else 100
    table = Table(box=None, header_style="bold", title=f"orçamento {_month_label(month)}")
    for col in ("categoria", "gasto", "limite", "", "resta"):
        table.add_column(col, justify="left" if col in ("categoria", "") else "right")
    for ln in lines:
        rest = (ln.budget_cents or 0) - ln.total_cents
        table.add_row(
            ln.name,
            format_brl(ln.total_cents),
            format_brl(ln.budget_cents or 0),
            _bar(ln.used_pct or 0) + f" {ln.used_pct:.0f}%",
            _money(rest),
        )
    console.print(table)
    console.print(f"[dim]{elapsed:.0f}% do mês já passou[/]")


@orcamento_app.command("definir")
@handle_errors
def orcamento_definir(
    categoria: str,
    valor: str,
    mes: Annotated[
        str | None, typer.Option("--mes", "-m", help="Só para um mês (padrão: todo mês).")
    ] = None,
) -> None:
    """Define o limite mensal de gasto de uma categoria."""
    conn = _conn()
    category = ledger.find_category(conn, categoria)
    month = budget.parse_month(mes) if mes else None
    budget.set_budget(conn, category, abs(parse_brl(valor)), month)
    when = _month_label(month) if month else "todo mês"
    console.print(f"[green]✔[/] {category.name}: até {format_brl(abs(parse_brl(valor)))} ({when})")


@orcamento_app.command("limite")
@handle_errors
def orcamento_limite(
    valor: Annotated[str | None, typer.Argument(help="Limite total de gasto por mês.")] = None,
    remover: Annotated[bool, typer.Option("--remover", help="Tira o limite.")] = False,
) -> None:
    """Limite do ciclo da fatura: fatura sem recorrentes + recorrentes (cartão e diretos)."""
    conn = _conn()
    if remover:
        budget.set_limit(conn, None)
        console.print("[green]✔[/] limite removido")
        return
    if valor:
        budget.set_limit(conn, abs(parse_brl(valor)))
        console.print(f"[green]✔[/] limite por ciclo: {format_brl(abs(parse_brl(valor)))}")
    lim = spending.compute(conn)
    if lim is None:
        console.print("[dim]sem limite; ex.: ft orcamento limite 3000[/]")
        return
    _print_limit(lim)


def _print_limit(lim: spending.CycleLimit) -> None:
    color = "green" if lim.used_pct < 80 else "yellow" if lim.used_pct <= 100 else "red"
    console.print(
        f"[bold]ciclo {lim.start.strftime('%d/%m')} a {lim.last_day.strftime('%d/%m')}[/]: "
        f"{format_brl(lim.spent_cents)} de {format_brl(lim.limit_cents)} "
        f"[{color}]{_bar(lim.used_pct)} {lim.used_pct:.0f}%[/] · "
        + (
            f"resta {format_brl(lim.remaining_cents)}"
            if lim.remaining_cents >= 0
            else f"[red]passou {format_brl(-lim.remaining_cents)}[/]"
        )
    )
    table = Table(box=None, show_header=False, padding=(0, 1))
    table.add_column(justify="left")
    table.add_column(justify="right")
    table.add_column(justify="left")
    open_card = sum(r.cents for r in lim.recurring if r.on_card and not r.paid)
    table.add_row(
        "  fatura atual (cartão)",
        format_brl(lim.card_bill_cents),
        f"[dim]inclui recorrentes do cartão; a cobrar {format_brl(open_card)}[/]",
    )
    table.add_row(
        "  recorrentes por transferência a pagar",
        format_brl(lim.direct_open_cents),
        f"[dim]já pagos {format_brl(lim.direct_paid_cents)} (fora do limite)[/]",
    )
    for r in lim.recurring:
        where = "cartão" if r.on_card else "transf."
        state = "[green]✔ pago[/]" if r.paid else "[yellow]a pagar[/]"
        table.add_row(
            f"    [dim]{r.rec_id:>2}[/] {r.description}",
            f"[dim]{format_brl(r.cents)}[/]",
            f"{state} [dim]{where}{' (manual)' if r.manual else ''}[/]",
        )
    console.print(table)
    if lim.forecast_cents:
        console.print(
            f"  [cyan]referência:[/] gastos esporádicos no cartão até "
            f"{lim.last_day.strftime('%d/%m')} ≈ {format_brl(lim.forecast_cents)} → "
            f"fecharia o ciclo em {format_brl(lim.projected_cents)} "
            f"({lim.projected_pct:.0f}% do limite)"
        )
        tops = [f for f in lim.forecast if f.remaining_cents][:5]
        console.print(
            "    [dim]"
            + " · ".join(f"{f.name} ≈ {format_brl(f.remaining_cents)}" for f in tops)
            + "[/]"
        )
    console.print(
        f"  [dim]avulsos da conta no ciclo (fora do limite): saíram "
        f"{format_brl(lim.sporadic_out_cents)} · entraram {format_brl(lim.sporadic_in_cents)}[/]"
    )


@orcamento_app.command("rm")
@handle_errors
def orcamento_rm(
    categoria: str, mes: Annotated[str | None, typer.Option("--mes", "-m")] = None
) -> None:
    """Remove o limite de uma categoria."""
    conn = _conn()
    category = ledger.find_category(conn, categoria)
    budget.remove_budget(conn, category, budget.parse_month(mes) if mes else None)
    console.print(f"[green]✔[/] orçamento de {category.name} removido")


@app.command()
@handle_errors
def projecao(
    dias: Annotated[
        int | None, typer.Option("--dias", help="Horizonte: 30, 60, 90... (padrão: config).")
    ] = None,
    sem_variaveis: Annotated[
        bool,
        typer.Option("--sem-variaveis", help="Só o que é certo: sem estimar o gasto do dia a dia."),
    ] = False,
) -> None:
    """Saldo disponível previsto: recebimentos, gastos fixos, faturas e gastos variáveis."""
    conn = _conn()
    dias = dias or int(config.get("projecao.dias"))
    p = projection.project(conn, days=dias, include_variable=False if sem_variaveis else None)
    console.print(
        f"[bold]disponível hoje[/] {_money(p.opening_cents)} → "
        f"em {dias} dias {_money(p.closing_cents)}"
    )
    values = [b for _, b in p.balances]
    color = "red" if p.first_negative else "green"
    console.print(f"[{color}]{projection.sparkline(values)}[/]")
    low_day, low = p.lowest
    console.print(f"[dim]menor saldo:[/] {_money(low)} em {format_date(low_day)}")
    if p.first_negative:
        console.print(f"[red]✘ fica negativo a partir de {format_date(p.first_negative)}[/]")
    if not p.events:
        console.print(
            "[dim]sem eventos: cadastre recorrências (ft recorrente sugerir) "
            "para uma projeção útil[/]"
        )
        return
    table = Table(box=None, header_style="bold")
    for col in ("data", "valor", "evento", "saldo"):
        table.add_column(col, justify="right" if col in ("valor", "saldo") else "left")
    running = dict(p.balances)
    for e in p.events:
        desc = e.description
        if e.estimated_cents:
            desc += f" [dim](≈{format_brl(e.estimated_cents)} estimados)[/]"
        table.add_row(format_date(e.date), _money(e.amount_cents), desc, _money(running[e.date]))
    console.print(table)
    if p.variable_daily_cents or any(p.card_variable_monthly.values()):
        monthly = round(p.variable_daily_cents * projection.DAYS_PER_MONTH)
        cards = sum(p.card_variable_monthly.values())
        console.print(
            f"[dim]gastos variáveis estimados (mediana de {projection.VARIABLE_MONTHS} meses): "
            f"{format_brl(monthly)}/mês nas contas, saem dia a dia; "
            f"{format_brl(cards)}/mês no cartão, entram nas faturas. "
            "Use --sem-variaveis para ver só o que é certo.[/]"
        )
    console.print(
        "[dim]considera contas correntes/poupança/dinheiro; investimentos e caixinhas ficam fora[/]"
    )


@app.command()
@handle_errors
def fatura(
    conta: Annotated[str | None, typer.Option("--conta", "-a", help="Cartão.")] = None,
    sem_variaveis: Annotated[
        bool, typer.Option("--sem-variaveis", help="Sem estimar gastos até o fechamento.")
    ] = False,
) -> None:
    """Fatura atual e como fica o saldo ao pagá-la (recebimentos e fixos até o vencimento)."""
    conn = _conn()
    cards = (
        [ledger.find_account(conn, conta)]
        if conta
        else [a for a in ledger.list_accounts(conn) if a.kind == "credit_card"]
    )
    if not cards:
        console.print("[dim]nenhum cartão cadastrado[/]")
        return
    for card in cards:
        o = projection.bill_outlook(conn, card, include_variable=False if sem_variaveis else None)
        if o is None:
            console.print(
                f"[bold]{card.name}[/]: defina o fechamento e o vencimento "
                "(o sync faz isso sozinho com dados do banco)"
            )
            continue
        _print_outlook(o)


def _print_outlook(o: projection.BillOutlook) -> None:
    days = (o.due - date.today()).days
    console.print(
        f"[bold]{o.card.name}[/] · fecha {format_date(o.closing)} · "
        f"vence {format_date(o.due)} [dim](em {days} dia(s))[/]"
    )
    for due, cents in o.closed_unpaid:
        console.print(
            f"  [yellow]fatura fechada a pagar[/] {format_brl(cents)} em {format_date(due)}"
        )
    table = Table(box=None, show_header=False, padding=(0, 1))
    table.add_column(justify="left")
    table.add_column(justify="right")
    table.add_row("fatura hoje", format_brl(o.current_cents))
    if o.estimated_cents:
        table.add_row(
            "[dim]+ gastos estimados até o fechamento[/]",
            f"[dim]{format_brl(o.estimated_cents)}[/]",
        )
        table.add_row("[bold]fatura prevista[/]", f"[bold]{format_brl(o.total_cents)}[/]")
    table.add_row("", "")
    table.add_row("disponível hoje", _money(o.opening_cents))
    if o.incomes_cents:
        table.add_row("+ recebimentos até o vencimento", _money(o.incomes_cents))
    if o.fixed_cents:
        table.add_row("- gastos fixos até o vencimento", _money(-o.fixed_cents))
    if o.other_bills_cents:
        table.add_row("- outras faturas antes", _money(-o.other_bills_cents))
    if o.variable_cents:
        table.add_row("[dim]- gastos variáveis estimados[/]", _money(-o.variable_cents))
    table.add_row("[bold]saldo no vencimento, antes de pagar[/]", _money(o.before_cents))
    table.add_row(f"- fatura {o.card.name}", _money(-o.total_cents))
    table.add_row("[bold]saldo depois de pagar[/]", f"[bold]{_money(o.after_cents)}[/]")
    console.print(table)
    if o.after_cents < 0:
        console.print(
            f"  [red]✘ faltam {format_brl(-o.after_cents)} para pagar a fatura inteira[/]"
        )
    if not o.incomes_cents:
        console.print(
            "  [dim]nenhum recebimento previsto: cadastre o salário "
            "(ft recorrente criar Salário +VALOR --dia N)[/]"
        )


# --------------------------------------------------------------------------- metas


def _parse_deadline(text: str | None) -> date | None:
    if not text:
        return None
    t = text.strip()
    parts = t.split("/")
    if len(parts) == 2 and len(parts[1]) == 4:  # mm/aaaa: último dia do mês
        _, end = budget.month_bounds(budget.parse_month(t))
        return end - timedelta(days=1)
    return parse_date(t)


@meta_app.command("criar")
@handle_errors
def meta_criar(
    nome: str,
    valor: Annotated[str, typer.Argument(help="Valor alvo.")],
    prazo: Annotated[str | None, typer.Option("--prazo", help="12/2027 ou 31/12/2027.")] = None,
    conta: Annotated[
        str | None,
        typer.Option("--conta", "-a", help="Acompanhar o saldo desta conta (ex.: a reserva)."),
    ] = None,
) -> None:
    """Cria uma meta de economia."""
    conn = _conn()
    goal = goals.create(
        conn,
        nome,
        abs(parse_brl(valor)),
        deadline=_parse_deadline(prazo),
        account=ledger.find_account(conn, conta) if conta else None,
    )
    console.print(f"[green]✔[/] meta [bold]{goal.name}[/]: {format_brl(goal.target_cents)}")


@meta_app.command("ls")
@handle_errors
def meta_ls() -> None:
    """Progresso das metas e quanto guardar por mês para chegar no prazo."""
    conn = _conn()
    gs = goals.list_all(conn)
    if not gs:
        console.print('[dim]nenhuma meta; ex.: ft meta criar "Reserva" 20000 --prazo 12/2027[/]')
        return
    table = Table(box=None, header_style="bold")
    for col in ("meta", "guardado", "alvo", "", "prazo", "por mês"):
        table.add_column(col, justify="right" if col in ("guardado", "alvo", "por mês") else "left")
    for g in gs:
        pr = goals.progress(conn, g)
        monthly = pr.monthly_needed_cents
        table.add_row(
            g.name + (" [green]✔[/]" if pr.done else ""),
            format_brl(pr.saved_cents),
            format_brl(g.target_cents),
            _bar(pr.pct, progress=True) + f" {pr.pct:.0f}%",
            format_date(g.deadline) if g.deadline else "[dim]—[/]",
            format_brl(monthly) if monthly else "[dim]—[/]",
        )
    console.print(table)


@meta_app.command("aportar")
@handle_errors
def meta_aportar(
    meta: str,
    valor: Annotated[str, typer.Argument(help="Valor (negativo para retirar).")],
    data: Annotated[str | None, typer.Option("--data", "-d")] = None,
    nota: Annotated[str | None, typer.Option("--nota", "-n")] = None,
) -> None:
    """Registra um aporte numa meta sem conta vinculada."""
    conn = _conn()
    goal = goals.find(conn, meta)
    goals.contribute(conn, goal, parse_brl(valor), parse_date(data), nota)
    pr = goals.progress(conn, goal)
    console.print(f"[green]✔[/] {goal.name}: {format_brl(pr.saved_cents)} ({pr.pct:.0f}%)")


@meta_app.command("rm")
@handle_errors
def meta_rm(meta: str) -> None:
    """Apaga uma meta e seus aportes."""
    conn = _conn()
    goal = goals.find(conn, meta)
    if not _confirm(f"Apagar a meta {goal.name}?"):
        raise typer.Exit(1)
    goals.delete(conn, goal)
    console.print(f"[green]✔[/] meta {goal.name} apagada")


# --------------------------------------------------------------------------- investimentos


@invest_app.command("atualizar")
@handle_errors
def investimento_atualizar(
    conta: str,
    valor: Annotated[str, typer.Argument(help="Valor atual (de mercado) do investimento.")],
    data: Annotated[str | None, typer.Option("--data", "-d")] = None,
) -> None:
    """Informa o valor atual; a diferença vira rendimento (ou desvalorização)."""
    conn = _conn()
    account = ledger.find_account(conn, conta)
    tx = investments.update_value(conn, account, abs(parse_brl(valor)), parse_date(data))
    if tx is None:
        console.print(f"[green]✔[/] {account.name}: valor confere, nada a ajustar")
    else:
        console.print(
            f"[green]✔[/] {account.name}: {tx.description} {_money(tx.amount_cents, signed=True)}"
        )


@invest_app.command("ls")
@handle_errors
def investimento_ls() -> None:
    """Saldo, aportes líquidos e rendimento de cada investimento."""
    conn = _conn()
    items = investments.status(conn)
    auto = investments.auto_invested(conn)
    if not items and not auto:
        console.print(
            "[dim]nenhum investimento; crie com ft conta criar Tesouro --tipo investimento[/]"
        )
        return
    if items:
        table = Table(box=None, header_style="bold")
        for col in ("conta", "saldo", "aportado", "rendimento", "atualizado"):
            table.add_column(col, justify="left" if col in ("conta", "atualizado") else "right")
        for it in items:
            pct = f" ({it.yield_pct:+.1f}%)" if it.yield_pct is not None else ""
            table.add_row(
                it.account.name,
                format_brl(it.balance_cents),
                format_brl(it.contributed_cents),
                _money(it.yield_cents, signed=True) + pct,
                format_date(it.last_update) if it.last_update else "[dim]nunca[/]",
            )
        console.print(table)
        total = sum(it.balance_cents for it in items)
        console.print(f"[dim]total investido:[/] {format_brl(total)}")
    for name, cents, when in auto:
        console.print(
            f"[dim]caixinhas/aplicação automática em {name}: {format_brl(cents)} "
            f"(Pluggy, {format_date(when[:10])})[/]"
        )


# --------------------------------------------------------------------------- M7


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return str(n)


@backup_app.callback()
def backup_root(ctx: typer.Context) -> None:
    """Sem subcomando: faz um backup agora."""
    if ctx.invoked_subcommand is None:
        backup_agora()


@backup_app.command("agora")
@handle_errors
def backup_agora() -> None:
    """Faz um backup agora (e aplica a rotação)."""
    _conn().close()
    made = backup.create(db_path(), reason="manual")
    removed = backup.prune()
    console.print(f"[green]✔[/] backup em [bold]{made.path}[/] ({_size(made.size)}, verificado)")
    if removed:
        console.print(f"[dim]rotação: {len(removed)} backup(s) antigo(s) removido(s)[/]")


@backup_app.command("ls")
@handle_errors
def backup_ls() -> None:
    """Lista os backups (mais novo primeiro)."""
    items = backup.list_backups()
    console.print(f"[dim]pasta: {config.backup_dir()}[/]")
    if not items:
        console.print("[dim]nenhum backup ainda; faça um com ft backup[/]")
        return
    table = Table(box=None, header_style="bold")
    for col in ("quando", "motivo", "tamanho", "arquivo"):
        table.add_column(col, justify="right" if col == "tamanho" else "left")
    for b in items:
        table.add_row(
            b.taken_at.strftime("%d/%m/%Y %H:%M"), b.reason or "", _size(b.size), b.path.name
        )
    console.print(table)


@backup_app.command("restaurar")
@handle_errors
def backup_restaurar(
    arquivo: Annotated[str, typer.Argument(help="Nome do backup (de ft backup ls) ou caminho.")],
    sim: Annotated[bool, typer.Option("--sim", "-y", help="Não pedir confirmação.")] = False,
) -> None:
    """Substitui o banco atual por um backup (o estado atual é salvo antes)."""
    path = Path(arquivo).expanduser()
    if not path.exists():
        path = config.backup_dir() / arquivo
    if not path.exists():
        raise backup.BackupError(f"backup não encontrado: {arquivo}")
    if not sim and not _confirm(f"Substituir o banco atual por {path.name}?"):
        raise typer.Exit(1)
    safety = backup.restore(path, db_path())
    _conn().close()  # aplica migrações se o backup for de uma versão anterior
    console.print(f"[green]✔[/] banco restaurado de {path.name}")
    if safety:
        console.print(f"[dim]o estado anterior ficou em {safety.path.name}[/]")


@config_app.callback()
def config_root(ctx: typer.Context) -> None:
    """Sem subcomando: mostra a configuração efetiva."""
    if ctx.invoked_subcommand is None:
        config_ls()


@config_app.command("ls")
@handle_errors
def config_ls() -> None:
    """Mostra cada opção, seu valor e de onde veio."""
    console.print(f"[dim]arquivo: {config.config_path()}[/]")
    table = Table(box=None, header_style="bold")
    for col in ("chave", "valor", "", "descrição"):
        table.add_column(col)
    for key, (value, in_file) in config.effective().items():
        shown = ("sim" if value else "não") if isinstance(value, bool) else str(value)
        if key == "backup.pasta" and not value:
            shown = f"[dim]{config.backup_dir()}[/]"
        table.add_row(
            key, shown, "" if in_file else "[dim]padrão[/]", f"[dim]{config.SETTINGS[key].help}[/]"
        )
    console.print(table)


@config_app.command("definir")
@handle_errors
def config_definir(chave: str, valor: str) -> None:
    """Altera uma opção. Ex.: ft config definir backup.pasta ~/Nextcloud/ft-backups"""
    value = config.set_value(chave, valor)
    console.print(f"[green]✔[/] {chave} = {value}")


@app.command()
@handle_errors
def diagnostico() -> None:
    """Verifica banco, permissões, backups, credenciais e conexões."""
    import stat

    from .db import latest_version

    ok, warn, bad = "[green]✔[/]", "[yellow]⚠[/]", "[red]✘[/]"
    path = db_path()
    console.print(f"financetracker {_version()} · banco [bold]{path}[/]")
    conn = _conn()
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    fks = conn.execute("PRAGMA foreign_key_check").fetchall()
    latest = latest_version()
    console.print(f"{ok if version == latest else bad} schema v{version} (atual v{latest})")
    console.print(f"{ok if integrity == 'ok' else bad} integridade: {integrity}")
    console.print(f"{ok if not fks else bad} chaves estrangeiras: {len(fks)} problema(s)")
    mode = stat.S_IMODE(path.stat().st_mode)
    console.print(
        f"{ok if mode & 0o077 == 0 else warn} permissões do banco: {oct(mode)}"
        + ("" if mode & 0o077 == 0 else " (outros usuários podem ler; rode chmod 600)")
    )
    counts = conn.execute(
        "SELECT (SELECT COUNT(*) FROM accounts), (SELECT COUNT(*) FROM transactions), "
        "(SELECT COUNT(*) FROM transactions WHERE category_id IS NULL)"
    ).fetchone()
    console.print(
        f"{ok} {counts[0]} conta(s), {counts[1]} lançamento(s), {counts[2]} sem categoria"
    )
    items = backup.list_backups()
    if not items:
        console.print(f"{warn} nenhum backup em {config.backup_dir()}")
    else:
        age = datetime.now() - items[0].taken_at
        icon = ok if age.days < 2 else warn
        console.print(
            f"{icon} {len(items)} backup(s); o último há {age.days} dia(s) "
            f"[dim]({config.backup_dir()})[/]"
        )
    try:
        pluggy.load_credentials()
        console.print(f"{ok} credenciais da Pluggy no chaveiro do sistema")
    except pluggy.PluggyError as exc:
        console.print(f"{warn} Pluggy: {exc}")
    for row in pluggy.list_items(conn):
        label = row["label"] or row["item_id"][:8]
        if row["last_sync_error"]:
            console.print(f"{bad} {label}: erro no último sync ({row['last_sync_error'][:60]})")
        else:
            last = _local_ts(row["last_sync_at"])
            console.print(f"{ok} {label}: {row['status'] or '—'}, último sync {last}")
    _consent_warnings(conn)


@app.command()
@handle_errors
def exportar(
    arquivo: Annotated[Path, typer.Argument(help="Arquivo CSV de saída.")],
    conta: Annotated[str | None, typer.Option("--conta", "-a")] = None,
    de: Annotated[str | None, typer.Option("--de")] = None,
    ate: Annotated[str | None, typer.Option("--ate")] = None,
) -> None:
    """Exporta lançamentos para CSV (abre no LibreOffice/Excel/Sheets)."""
    import csv

    conn = _conn()
    txs = ledger.list_transactions(
        conn,
        account=ledger.find_account(conn, conta) if conta else None,
        start=parse_date(de) if de else None,
        end=parse_date(ate) if ate else None,
        limit=None,
    )
    arquivo = arquivo.expanduser()
    if arquivo.exists() and not _confirm(f"{arquivo} já existe. Sobrescrever?"):
        raise typer.Exit(1)
    with arquivo.open("w", newline="", encoding="utf-8-sig") as f:  # BOM: Excel lê acentos
        w = csv.writer(f, delimiter=";")
        w.writerow(
            [
                "id",
                "data",
                "valor",
                "descrição",
                "categoria",
                "conta",
                "status",
                "transferência",
                "parcela",
                "observação",
            ]
        )
        for t in reversed(txs):
            w.writerow(
                [
                    t.id,
                    t.date.isoformat(),
                    f"{t.amount_cents / 100:.2f}".replace(".", ","),
                    t.description,
                    t.category_name or "",
                    t.account_name,
                    t.status,
                    "sim" if t.transfer_id else "",
                    f"{t.installment_n}/{t.installment_total}" if t.installment_total else "",
                    t.note or "",
                ]
            )
    os.chmod(arquivo, 0o600)
    console.print(f"[green]✔[/] {len(txs)} lançamento(s) em [bold]{arquivo}[/]")


def main() -> None:
    app()


if __name__ == "__main__":
    main()


# --------------------------------------------------------------------------- planejados


@planejado_app.callback()
def planejado_default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        planejado_ls(todos=False)


@planejado_app.command("criar")
@handle_errors
def planejado_criar(
    descricao: Annotated[str, typer.Argument(help="Ex.: IPVA, Viagem, Reembolso.")],
    valor: Annotated[str, typer.Argument(help="1200 (gasto) ou +500 (entrada).")],
    data: Annotated[str, typer.Option("--data", "-d", help="Quando: 15/01/2027.")],
    conta: Annotated[
        str | None, typer.Option("--conta", "-a", help="Conta ou cartão (padrão: conta padrão).")
    ] = None,
    categoria: Annotated[str | None, typer.Option("--categoria", "-c")] = None,
    padrao: Annotated[
        str | None,
        typer.Option("--padrao", "-p", help="Trecho da descrição no extrato (ajuda a reconhecer)."),
    ] = None,
    tolerancia: Annotated[int, typer.Option("--tolerancia", help="Variação aceita, em %.")] = 15,
) -> None:
    """Cadastra um gasto/entrada pontual. Ex.: ft planejado criar IPVA 1200 -d 15/01/2027"""
    conn = _conn()
    category = ledger.find_category(conn, categoria) if categoria else None
    p = planned.create(
        conn,
        description=descricao,
        amount_cents=_signed_amount(valor, receita=False, category=category),
        due=parse_date(data),
        account=ledger.find_account(conn, conta) if conta else None,
        category=category,
        pattern=padrao,
        tolerance_pct=tolerancia,
    )
    console.print(
        f"[green]✔[/] planejado {p.id}: [bold]{p.description}[/] {_money(p.amount_cents)} "
        f"em {format_date(p.due_date)}"
    )
    for done in planned.match(conn):
        console.print(
            f"  [dim]{done.description} já aconteceu: ligado ao lançamento {done.transaction_id}[/]"
        )


@planejado_app.command("ls")
@handle_errors
def planejado_ls(
    todos: Annotated[bool, typer.Option("--todos", help="Inclui os já realizados.")] = False,
) -> None:
    """Lista os planejados (pendentes, por data)."""
    conn = _conn()
    items = planned.list_all(conn, include_done=todos)
    if not items:
        console.print("[dim]nada planejado; ex.: ft planejado criar IPVA 1200 -d 15/01/2027[/]")
        return
    accounts = {a.id: a.name for a in ledger.list_accounts(conn, include_archived=True)}
    today = date.today()
    table = Table(box=None, header_style="bold")
    for col in ("id", "data", "descrição", "valor", "conta", "situação"):
        table.add_column(col, justify="right" if col in ("id", "valor") else "left")
    for p in items:
        if p.done:
            state = "[green]✔ realizado[/]" + (
                f" [dim](lanç. {p.transaction_id})[/]" if p.transaction_id else ""
            )
        elif p.due_date < today:
            state = "[yellow]atrasado[/]"
        else:
            state = f"em {(p.due_date - today).days} dia(s)"
        table.add_row(
            str(p.id),
            format_date(p.due_date),
            p.description,
            _money(p.amount_cents),
            accounts.get(p.account_id, "padrão"),
            state,
        )
    console.print(table)
    pending = [p for p in items if not p.done]
    if pending:
        console.print(
            f"[dim]pendente: {_money(sum(p.amount_cents for p in pending))} "
            "(entra na projeção; ft projecao)[/]"
        )


@planejado_app.command("feito")
@handle_errors
def planejado_feito(
    planejado_id: int,
    lancamento: Annotated[
        int | None, typer.Option("--lancamento", "-l", help="ID do lançamento (ft ls).")
    ] = None,
) -> None:
    """Marca como realizado (opcionalmente ligado a um lançamento)."""
    conn = _conn()
    p = planned.mark_done(conn, planejado_id, lancamento)
    console.print(f"[green]✔[/] {p.description} realizado; saiu da projeção")


@planejado_app.command("desfazer")
@handle_errors
def planejado_desfazer(planejado_id: int) -> None:
    """Volta a pendente (ex.: foi ligado ao lançamento errado)."""
    conn = _conn()
    p = planned.undo(conn, planejado_id)
    console.print(f"[green]✔[/] {p.description} voltou a pendente")


@planejado_app.command("rm")
@handle_errors
def planejado_rm(planejado_id: int) -> None:
    """Remove um planejado."""
    conn = _conn()
    p = planned.delete(conn, planejado_id)
    console.print(f"[green]✔[/] planejado {p.description} removido")
