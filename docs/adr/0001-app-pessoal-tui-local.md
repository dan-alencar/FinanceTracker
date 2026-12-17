# ADR 0001: App financeiro pessoal em terminal (TUI), local-first, com Open Finance

- **Status:** Proposto
- **Data:** 2026-12-17
- **Substitui:** a arquitetura web (React + Express + Supabase), congelada na branch `archive/web-mvp`

## Contexto

O FinanceTracker passou por um CLI em Python, uma spec de SaaS gamificado ("Dwarven Guild")
e um MVP web. O mapeamento dessa fase está em `docs/MAPEAMENTO.md`, na branch `archive/web-mvp`.
Agora o objetivo é **uso individual**: organizar as **minhas** finanças com uma interface simples,
de preferência no terminal e com um mascote animado (no estilo do buddy do Claude Code),
e com a maior automação possível a partir dos meus bancos, **Nubank e Banco do Brasil**.

Restrições levantadas:
- Nenhum dos dois bancos oferece API pública de extrato para pessoa física. O acesso automatizado
  passa pelo Open Finance Brasil, por meio de um agregador.
- O **Meu Pluggy** é gratuito para uso pessoal, sem prazo de expiração e sem aprovação, com até 5
  conexões do mesmo titular. Ele expõe a mesma API REST do plano pago. Os dados são atualizados
  pela Pluggy a cada 24 h. O consentimento expira e precisa ser renovado manualmente em meu.pluggy.ai.
- O MVP web tinha um núcleo financeiro bom (valores em centavos, livro-razão, idempotência).
  Já a infraestrutura (servidor, nuvem, autenticação de vários usuários) não faz sentido para um usuário só.

## Decisões

| Tema | Decisão |
|---|---|
| Fontes de dados | **Pluggy (automático) + importação OFX/CSV (plano B) + lançamento manual**, todas alimentando o mesmo livro-razão |
| Celular | Fora do escopo. A sincronização com os bancos cobre os gastos do dia a dia |
| Linguagem/UI | **Python + Textual** (TUI) e **Typer** (comandos `ft ...`), sobre o mesmo núcleo |
| Armazenamento | **SQLite próprio**, local, valores em **centavos inteiros** |
| Cartão de crédito | **Controle de fatura**: fechamento/vencimento, parcelas futuras, comprometimento da renda |
| Escopo funcional | Básico (contas, lançamentos, categorias, metas, orçamento, resumo) + **recorrências, projeção de fluxo de caixa, regras de categorização e investimentos** |
| Mascote | **Anão do Dwarven Guild** em ASCII, que **só reage** ao estado financeiro (sem XP, loja ou texto) |
| Sincronização | **Ao abrir a TUI (em segundo plano) + `ft sync`** |
| Segredos | Credenciais da Pluggy no **keyring** do sistema. Banco de dados como arquivo comum com permissão 600 |
| Backup | **Automático e rotativo** (API de backup do SQLite) para uma pasta configurável, que pode estar sincronizada |
| Plataforma | **Linux**, sem dependências exclusivas dele (`platformdirs`, `keyring`) para portar depois |
| Repositório | Recomeçar na `main`. A versão web segue em `archive/web-mvp` |

## Arquitetura

```
                 ┌──────────────── interfaces ────────────────┐
                 │  TUI (Textual)  + mascote    CLI (Typer)   │
                 └──────────────────────┬─────────────────────┘
                                        │
                 ┌──────────────── serviços ──────────────────┐
                 │ saldos · faturas · orçamento · metas ·     │
                 │ recorrências · projeção · investimentos ·  │
                 │ humor do mascote (estado → expressão)      │
                 └──────────────────────┬─────────────────────┘
                                        │
  ┌──── fontes ────┐   ┌──── pipeline de importação ────┐   ┌── armazenamento ──┐
  │ Pluggy (API)   │──▶│ normalizar → deduplicar →      │──▶│ SQLite + migrações│
  │ OFX / CSV      │──▶│ categorizar (regras) →         │   │ backup rotativo   │
  │ Manual         │──▶│ associar fatura/parcela/       │   └───────────────────┘
  └────────────────┘   │ recorrência                    │
                       └────────────────────────────────┘
```

Princípios:
- **O núcleo não conhece a interface.** A TUI e a CLI só chamam serviços, o que deixa a porta aberta para
  um canal móvel futuro (por exemplo, um bot) sem reescrita.
- **Toda fonte passa pelo mesmo pipeline.** Uma transação vinda da Pluggy, de um OFX ou digitada à mão
  vira o mesmo registro. A deduplicação usa `(fonte, id_externo)` e, entre fontes diferentes,
  uma heurística de data, valor e descrição com confirmação do usuário.
- **Valores em centavos (`int`)** em todo o sistema. O formato BRL (`R$ 1.234,56`) só aparece na apresentação.
- **Lançamento simples com sinal por conta.** Transferências entre contas próprias (como o pagamento
  da fatura ou a aplicação em investimento) são um par de lançamentos ligados por `transfer_id`, para
  não contar duas vezes como gasto. O livro-razão de partidas dobradas do MVP web é mais do que um
  usuário só precisa.

### Modelo de dados (rascunho, a validar com a PoC)

| Tabela | Campos principais |
|---|---|
| `accounts` | id, nome, tipo (`checking`, `savings`, `credit_card`, `investment`, `cash`), instituição, `external_id`, `closing_day`, `due_day`, ativo |
| `transactions` | id, account_id, data, `amount_cents` (com sinal), descrição, descrição_bruta, category_id, status (`pending`/`posted`/`projected`), fonte (`pluggy`/`ofx`/`csv`/`manual`/`recurrence`), `external_id`, `bill_id`, parcela n/total, `purchase_date`, `transfer_id`, `recurrence_id`, observação. Única: `(fonte, external_id)` |
| `card_bills` | id, account_id, data de fechamento, data de vencimento, `total_cents`, status (`open`/`closed`/`paid`), `external_id` |
| `categories` | id, nome, pai, tipo (receita/despesa), ativa |
| `rules` | id, campo, padrão (contém/regex), category_id, prioridade, origem (manual/aprendida) |
| `recurrences` | id, descrição, `amount_cents`, conta, categoria, frequência (mensal/semanal/anual/a cada N), dia, início, fim, tolerância para conciliação |
| `budgets` | mês, category_id, `limit_cents` |
| `goals` / `goal_contributions` | meta, valor alvo, prazo; aportes vinculados a transações |
| `investment_snapshots` | account_id, data, `balance_cents` (saldo informado à mão ou vindo da Pluggy) |
| `sync_state` | fonte, item_id, última sincronização, status, expiração do consentimento |
| `schema_version` | controle de migrações |

### Cartão de crédito
- Cada compra é atribuída a uma fatura conforme o dia de fechamento do cartão. Quando a Pluggy fornecer
  `billId`, ele é usado diretamente.
- Compras parceladas geram as parcelas futuras como lançamentos `projected` nas faturas seguintes,
  que são conciliados quando a parcela real chega.
- O pagamento da fatura é uma transferência (conta corrente → cartão), não um gasto. Os gastos são as compras.

### Projeção de fluxo de caixa
Saldo atual das contas + recorrências futuras + faturas abertas e futuras (incluindo parcelas) +
lançamentos `projected`, dia a dia, para 30, 60 ou 90 dias. Destaca o menor saldo do período e os dias negativos.

### Mascote
- Sprites ASCII do anão com alguns quadros por estado: **contente**, **neutro**, **preocupado**,
  **minerando** (durante a sincronização) e **dormindo** (inativo).
- O estado vem de um serviço puro (`humor(snapshot) → estado`) baseado em regras: orçamento estourado,
  fatura acima de X% da renda, projeção com saldo negativo, meta atingida etc.
- A animação usa timers do Textual. A flag `--sem-animacao` (e a variável `NO_COLOR`) desliga animação e cores.

### Stack

| Uso | Escolha |
|---|---|
| Python | 3.12+, gerenciado por **uv** (o sistema tem 3.9) |
| TUI / CLI | Textual / Typer |
| HTTP | httpx |
| OFX | ofxtools (a avaliar na etapa de importação) |
| Banco | `sqlite3` da biblioteca padrão, SQL explícito e migrações numeradas (sem ORM) |
| Config / segredos | `platformdirs` (caminhos), `tomllib` (config), `keyring` (Pluggy) |
| Qualidade | pytest, ruff, mypy (leve) |

Locais (Linux): dados em `~/.local/share/financetracker/ft.db`; configuração em
`~/.config/financetracker/config.toml`; backups em pasta configurável. **Nenhum dado real no repositório.**

## Alternativas consideradas
- **Supabase-only / web.** Daria acesso pelo celular, mas traz nuvem, autenticação e dependência de
  serviço sem necessidade. Fica preservada em `archive/web-mvp`.
- **Go + Bubble Tea / Rust + Ratatui.** Geram binário único, mas têm menos bibliotecas de finanças e OFX
  e mais esforço de desenvolvimento.
- **Beancount/hledger como formato.** Dariam relatórios maduros e dados versionáveis, mas deixam faturas,
  parcelas e projeções mais difíceis de modelar. Um export para Beancount pode vir no futuro.
- **Integração direta com os bancos.** Não existe para pessoa física (o Nubank não tem API; a do BB é voltada a empresas).

## Consequências
- ✅ Zero infraestrutura: um arquivo de dados, sem servidor e sem custo.
- ✅ A automação de extratos via Open Finance tem fallback local (OFX/CSV) se a Pluggy falhar.
- ⚠️ Os dados bancários passam pela Pluggy, um terceiro (somente leitura, revogável no app do banco).
- ⚠️ O consentimento expira. O app precisa avisar e orientar a reconexão em meu.pluggy.ai.
- ⚠️ A cobertura de campos no plano pessoal (categoria, parcelas, faturas) é incerta. Daí a PoC.
- ⚠️ Sem acesso pelo celular.

## Prova de conceito (M0)
O script `poc/pluggy_poc.py` responde, com os dados reais:
1. O que vem de cada conta (corrente, cartão, investimentos) do Nubank e do BB, e com quantos dias de histórico.
2. Se `category`, `creditCardMetadata.installmentNumber/totalInstallments/billId` e `purchaseDate` vêm preenchidos no plano pessoal.
3. Se `/bills` (faturas) e `/investments` estão disponíveis.
4. A convenção de sinal do `amount` em conta corrente e no cartão.
5. Se transações `PENDING` mantêm o mesmo `id` ao virarem `POSTED`, o que é crucial para a deduplicação.
   Para isso, é preciso rodar a PoC duas vezes, com alguns dias de intervalo, e comparar os JSON.
6. Se o item expõe a data de expiração do consentimento.

## Roadmap

| Marco | Entrega |
|---|---|
| **M0** | PoC Pluggy + este ADR revisado com os resultados |
| **M1** ✅ | Reset da `main`; projeto `uv`; núcleo (dinheiro, modelos), SQLite + migrações; CLI `ft add/ls/saldo`; testes |
| **M2** | Categorias e regras; importação OFX/CSV com deduplicação |
| **M3** | Sincronização com a Pluggy (`ft sync`), `sync_state`, aviso de consentimento |
| **M4** | TUI: painel, lançamentos, revisão/categorização; mascote anão animado |
| **M5** | Cartão: faturas, parcelas, pagamento como transferência; recorrências e conciliação |
| **M6** | Projeção de fluxo de caixa; orçamento mensal; metas; investimentos |
| **M7** | Backup rotativo, config, polimento, empacotamento (`uv tool install`) |
