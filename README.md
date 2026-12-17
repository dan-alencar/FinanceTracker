# FinanceTracker

Organização financeira **pessoal** no terminal: contas, gastos e recebimentos, cartão com
faturas e parcelas, recorrências, orçamento, metas, investimentos e projeção de saldo, com
sincronização com o Nubank via Open Finance (Meu Pluggy) e um anão guardião do tesouro.

As decisões de arquitetura e o roadmap estão em
[`docs/adr/0001-app-pessoal-tui-local.md`](docs/adr/0001-app-pessoal-tui-local.md).

> Estado atual: **M7 (v0.7.0)**: todos os marcos do roadmap concluídos. Pendente: integração com o BB.

## Instalação

Requer o [uv](https://docs.astral.sh/uv/). Ele instala o Python 3.12 sozinho, sem mexer no Python do sistema.

```bash
# direto do GitHub
uv tool install git+https://github.com/dan-alencar/FinanceTracker

# ou de um clone local (repita após atualizar o código)
uv tool install --force --reinstall .

ft --version
ft diagnostico     # confere banco, backups, credenciais e conexões
```

Para desenvolver: `uv sync` e `uv run ft ...`.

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

### Importar extratos

```bash
ft importar extrato.ofx -a BB                        # OFX do BB (ou de qualquer banco)
ft importar NU_2026-12.csv -a nubank                 # CSV da conta Nubank (detectado sozinho)
ft importar Nubank_2026-12-10.csv -a "cartao nu"     # CSV da fatura Nubank
ft importar planilha.csv -a BB --simular             # CSV genérico; só mostra, não grava
```

Reimportar o mesmo arquivo, ou um período que se sobrepõe, não duplica nada. A deduplicação
usa o id do banco (FITID, Identificador) ou, quando o arquivo não tem id, uma impressão
digital de data + valor + descrição. Linhas de saldo são ignoradas.

### Interface (TUI)

```bash
ft            # abre a TUI no terminal (sincroniza se o último sync tiver mais de 6 h)
ft tui --sem-sync
```

Atalhos: `c` categorizar · `r` regra a partir do lançamento · `s` sincronizar · `/` filtrar ·
`a` animação · `F5` atualizar · `q` sair. O anão reage ao estado das finanças: contente,
neutro, preocupado, minerando (durante o sync) ou dormindo (inativo).

### Sincronizar com o banco (Open Finance via Meu Pluggy)

```bash
keyring set financetracker pluggy_client_id          # uma vez (cole com Ctrl+Shift+V)
keyring set financetracker pluggy_client_secret
ft pluggy adicionar <ITEM_ID> --nome Nubank          # conexão MeuPluggy (dashboard.pluggy.ai)
ft sync                                              # 1º: 1 ano de histórico; depois, incremental
ft pluggy ls                                         # estado e validade do consentimento
ft faturas                                           # fatura aberta e faturas fechadas do cartão
ft conta renomear "Nubank Ultravioleta" "Cartão Nu"
```

### Transferências, parcelas e recorrências

```bash
ft transferir 500 --de nubank --para tesouro     # movimento entre contas: não é gasto
ft transferir 1200 --de nubank --para cartao     # pagamento de fatura (manual)
ft vincular 812 907 / ft desvincular 812         # juntar/separar duas pontas que já existem
ft conciliar                                     # vincula pares óbvios e liga recorrências
ft parcelas                                      # parcelas futuras já assumidas
ft faturas                                       # inclui as próximas faturas previstas
ft recorrente sugerir                            # padrões mensais encontrados no histórico
ft recorrente sugerir --aceitar 1,3
ft recorrente sugerir --ignorar 4                # não é recorrente: não sugerir mais
ft recorrente editar 6 -p unimed -v 615,88       # ajusta padrão/valor/conta e religa
ft recorrente marcar 7 / marcar 6 --a-pagar      # corrige pago/a pagar no ciclo atual
ft recorrente criar Aluguel 1500 --dia 5 -c moradia --padrao imobiliaria
ft recorrente ls                                 # último pagamento, próximo vencimento, atrasos
```

Depois de cada `ft sync`, o app avisa (uma vez por padrão) quando aparece uma possível
recorrência nova, sem cadastrar nada sozinho. Também depois de cada `ft sync` ou `ft importar`, a conciliação roda sozinha: o pagamento da fatura na
conta corrente e o "pagamento recebido" no cartão viram uma transferência (⇄), não um gasto.

### Resumo, orçamento, metas, investimentos e projeção

```bash
ft resumo                         # receitas, despesas por categoria e orçamento do mês
ft resumo --mes passado           # ou 11/2026, 2026-11
ft resumo --meses 6               # comparação mês a mês
ft orcamento definir alimentação 800
ft orcamento                      # gasto x limite no mês
ft meta criar "Viagem" 8000 --prazo 07/2027
ft meta criar "Reserva" 15000 --conta reserva   # acompanha o saldo da conta
ft meta aportar viagem 500
ft meta ls
ft conta criar "Tesouro" --tipo investimento
ft transferir 1000 --de nubank --para tesouro
ft investimento atualizar tesouro 1012,50       # a diferença vira rendimento
ft investimento ls
ft projecao --dias 60             # saldo previsto: recebimentos, fixos, faturas e variáveis
ft projecao --sem-variaveis       # só o que é certo (sem estimar o dia a dia)
ft fatura                         # fatura atual → prevista → saldo antes e depois de pagar
ft orcamento limite 3000          # limite do ciclo: fatura atual + recorrentes por transf. a pagar
ft planejado criar IPVA 1200 -d 15/01/2027 -p detran   # gasto pontual previsto (entra na projeção)
ft planejado                      # lista; feito ID / desfazer ID / rm ID
```

### Regras de categorização

```bash
ft ls -s                                             # o que ficou sem categoria
ft regra criar ifood -c alimentacao                  # descrição contém "ifood" (sem acento/caixa)
ft regra criar "^PIX .*ALUGUEL" --regex -c moradia --prioridade 10
ft regra criar maria --campo contraparte -c lazer --saida
ft regra ls | ft regra rm 3 | ft regra aplicar [--todas]
```

Ordem de decisão: **regras do usuário → categoria informada pelo banco (Pluggy) → sem categoria**.
Categoria escolhida à mão (`ft add -c`, `ft editar -c`) nunca é alterada por regras. Categorias
do tipo *transferência* (pagamento de fatura, aplicação, entre contas) não contam como gasto.

Valores aceitam `35,90`, `35.90`, `1.234,56` ou `R$ 1.234,56`. Datas aceitam `hoje`, `ontem`,
`dd/mm` (ano atual, ou o anterior se a data cair no futuro), `dd/mm/aa`, `dd/mm/aaaa` e `aaaa-mm-dd`.

## Dados

- Banco SQLite em `~/.local/share/financetracker/ft.db`, com permissão 600. A variável `FT_DB` muda o local.
- Valores guardados em **centavos inteiros**. Positivo entra na conta; negativo sai. No cartão,
  compras são negativas (a dívida cresce).
- **Nada de dado pessoal vai para o repositório.**
- **Backups** em `~/.local/share/financetracker/backups/` (ou na pasta configurada): um por dia,
  automático, mais um antes de cada atualização do banco e antes de restaurar. A rotação mantém
  7 diários, 4 semanais e 12 mensais. Cada cópia é verificada (`PRAGMA integrity_check`).

```bash
ft backup                        # backup agora
ft backup ls
ft backup restaurar ft-20261217-090000-auto.db
ft config                        # opções e valores atuais
ft config definir backup.pasta ~/Nextcloud/ft-backups   # pasta sincronizada = cópia fora do PC
ft config definir tui.animacao não
ft exportar ~/lancamentos.csv --de 01/01/2026           # CSV para planilha
```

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
  rules.py      regras de categorização + tradução das categorias da Pluggy
  importing/    leitores OFX/CSV e pipeline (deduplicar → categorizar → gravar)
  pluggy/       cliente da API, conversão (sinal, fuso, moeda) e ft sync
  transfers.py  pares de transferência (manual e automático)
  installments.py  parcelas futuras e faturas previstas
  recurrences.py   recorrências: calendário, conciliação, sugestões
  budget.py     resumo do mês e orçamento
  goals.py      metas
  investments.py   valor de mercado e rendimento
  projection.py    projeção do saldo disponível
  tui.py        interface Textual
  mascot.py     humor e sprites do anão
  config.py     caminhos e config.toml
  backup.py     backup verificado, rotação, restauro, abertura do banco
  cli.py        comandos `ft` (Typer + Rich)
poc/            prova de conceito do Meu Pluggy (M0)
tests/
```

## Histórico

- Versão web (React + Express + Supabase, "Dwarven Guild"): branch `archive/web-mvp`.
- Versão CLI original em Python (2025): commit `e3d22ee`.
- Documentos do conceito (PDF/LaTeX): tag `archive/develop`.
