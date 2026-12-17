"""Comandos `ft`. Toda a lógica fica em `ledger`; aqui só há parsing e apresentação."""

from __future__ import annotations

import functools
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import importing, ledger, pluggy, rules
from .config import db_path
from .dates import DateError, format_date, parse_date
from .db import connect
from .money import MoneyError, format_brl, parse_brl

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
app.add_typer(conta_app, name="conta")
app.add_typer(categoria_app, name="categoria")
app.add_typer(regra_app, name="regra")
app.add_typer(pluggy_app, name="pluggy")

console = Console()
err_console = Console(stderr=True)


def _conn() -> sqlite3.Connection:
    return connect(db_path())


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


@app.callback(invoke_without_command=True)
def root(ctx: typer.Context) -> None:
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
            (r["last_sync_at"] or "nunca")[:16].replace("T", " "),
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


def main() -> None:
    app()


if __name__ == "__main__":
    main()
