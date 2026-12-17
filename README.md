# FinanceTracker

Organização financeira **pessoal** no terminal: contas, gastos e recebimentos, com
sincronização com o Nubank e o BB via Open Finance (Meu Pluggy) nos próximos marcos.

As decisões de arquitetura e o roadmap estão em
[`docs/adr/0001-app-pessoal-tui-local.md`](docs/adr/0001-app-pessoal-tui-local.md).

> Estado atual: **M1**, núcleo + CLI. A TUI com o mascote vem no M4.

## Instalação

Requer o [uv](https://docs.astral.sh/uv/). Ele instala o Python 3.12 sozinho, sem mexer no Python do sistema.

```bash
uv sync                 # ambiente de desenvolvimento
uv run ft --help

# ou, para ter o comando `ft` disponível globalmente:
uv tool install --editable .
```

## Uso

```bash
ft init                                              # cria o banco local
ft conta criar "Nubank" --saldo 1.234,56             # a primeira conta vira a padrão
ft conta criar "Cartão BB" -t cartao --fechamento 3 --vencimento 10

ft add 35,90 almoço no bandejão -c alim              # gasto (categoria por prefixo)
ft add 3500 salário -c salario                       # categoria de receita => entrada
ft add +50 pix do joão                               # '+' => entrada
ft add 89,90 tênis -a cartao -d ontem                # outra conta e outra data

ft ls                                                # últimos lançamentos
ft ls -c alim --de 01/12 --ate hoje -b ifood         # filtros
ft saldo                                             # saldos e patrimônio (ou só `ft`)
ft editar 12 -v 40 -c lazer                          # sem sinal, mantém entrada/saída
ft rm 12

ft conta ls | ft conta padrao "Nubank" | ft categoria ls | ft categoria criar Pets
```

Valores aceitam `35,90`, `35.90`, `1.234,56` ou `R$ 1.234,56`. Datas aceitam `hoje`, `ontem`,
`dd/mm` (ano atual, ou o anterior se a data cair no futuro), `dd/mm/aa`, `dd/mm/aaaa` e `aaaa-mm-dd`.

## Dados

- Banco SQLite em `~/.local/share/financetracker/ft.db`, com permissão 600. A variável `FT_DB` muda o local.
- Valores guardados em **centavos inteiros**. Positivo entra na conta; negativo sai. No cartão,
  compras são negativas (a dívida cresce).
- **Nada de dado pessoal vai para o repositório.**

## Desenvolvimento

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Estrutura:

```
src/financetracker/
  money.py      centavos <-> "R$ 1.234,56"
  dates.py      "ontem", "15/12" -> date
  db/           conexão SQLite + migrações numeradas (migrations/NNNN_*.sql)
  ledger.py     serviços do núcleo (contas, categorias, lançamentos)
  cli.py        comandos `ft` (Typer + Rich)
poc/            prova de conceito do Meu Pluggy (M0)
tests/
```

## Histórico

- Versão web (React + Express + Supabase, "Dwarven Guild"): branch `archive/web-mvp`.
- Versão CLI original em Python (2025): commit `e3d22ee`.
- Documentos do conceito (PDF/LaTeX): tag `archive/develop`.
