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
- ✅ A cobertura de campos no plano pessoal é boa: categoria, parcelas e faturas vêm preenchidas (ver Resultados da PoC).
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

### Resultados (Nubank, 2026-12-17, janela de 90 dias)

Analisados só pela estrutura: campos, status, sinais e contagens. Nenhum valor ou descrição foi lido.

| # | Pergunta | Resultado | Consequência no modelo |
|---|---|---|---|
| 1 | O que vem | Item `MeuPluggy` com 2 contas: corrente (`CHECKING_ACCOUNT`) e cartão (`CREDIT_CARD`), além de 12 faturas fechadas (um ano). Transações de 90 dias: 75 na corrente e 207 no cartão. `/investments` veio **vazio**. As caixinhas aparecem só como o total `bankData.automaticallyInvestedBalance` (> 0); `reservedBalances` veio vazio. | Caixinhas viram uma conta `investment` alimentada por *snapshots* desse total. Investimentos do Nubank, se houver, entram manualmente. |
| 2 | Campos preenchidos | `category`/`categoryId`: **100%** nas duas contas (taxonomia da Pluggy, em inglês). No cartão: `billId` em 100% das efetivadas; `installmentNumber`, `totalInstallments` e `purchaseDate` em 100% das compras parceladas (`paymentType = INSTALLMENT`, 53 de 207); `payeeMCC` em 76%; `billForecastDate` (formato `AAAA-MM`) e `billPostDate` em 100%. Na corrente: `paymentData` em 100%, com método (PIX/TEF/OTHER), pagador e recebedor. `merchant` aparece pouco (19% a 24%); `descriptionRaw` é sempre igual a `description`; `balance` nunca vem. | Mapear `categoryId` da Pluggy para as nossas categorias, com o mapeamento editável; as regras do usuário têm prioridade. Regras podem usar o recebedor do PIX e o MCC. Parcelas futuras podem ser projetadas a partir de `installmentNumber/totalInstallments`. |
| 3 | Faturas e investimentos | `/bills` funciona: fechamento, vencimento, `totalAmount`, pagamento mínimo, `payments[]` e `financeCharges[]` (IOF, juros, multa). O fechamento é no dia 3 e o vencimento no dia 10, com ajuste para dia útil. A fatura aberta não vem em `/bills`: suas compras chegam `PENDING`, sem `billId` e com `billForecastDate` do mês de vencimento. | `card_bills` recebe as faturas fechadas da Pluggy (`external_id`). A fatura aberta é calculada a partir das `PENDING`. O dia de fechamento e de vencimento do cartão pode ser inferido das faturas. |
| 4 | Sinal do `amount` | Corrente: `DEBIT` é negativo e `CREDIT` é positivo, igual ao nosso modelo. **Cartão é invertido**: compra (`DEBIT`) é positiva; pagamento ou estorno (`CREDIT`) é negativo. | O importador inverte o sinal em contas `CREDIT`. |
| 5 | `PENDING` mantém o `id`? | Pendente. É preciso rodar a PoC de novo em 2 ou 3 dias e usar `poc/comparar_pendentes.py`. | Define se a deduplicação de pendentes pode usar só o `id` ou precisa de uma heurística (valor + data da compra). |
| 6 | Expiração do consentimento | `consentExpiresAt` vem preenchido (validade de 1 ano). `nextAutoSyncAt` indica sincronização diária da Pluggy. | `sync_state` guarda a expiração, e o app avisa com antecedência. |

Outras descobertas que afetam o modelo:
- **Fuso horário:** `date` vem em UTC com hora. Converter para `America/Sao_Paulo` muda o dia de 15% das transações (compras após as 21h). O importador deve converter antes de extrair a data.
- **Moeda estrangeira:** 3 compras em USD. Nelas, `amount` está em USD e `amountInAccountCurrency` em BRL. Usar o valor em BRL e guardar o valor e a moeda originais.
- **Dois cartões** (titular e adicional/virtual): `cardNumber` tem dois valores distintos. Guardar os últimos dígitos permite filtrar por cartão.
- **Transferências, que não são gasto:** `Same person transfer`, `Transfer - Internal` e `TRANSFERENCIA_MESMA_INSTITUICAO` (movimentos de caixinha, provavelmente), além de `Credit card payment` e `PAGAMENTO_FATURA`. Esses lançamentos precisam ser marcados como transferência para não inflar os gastos.
- **Soma das transações ≠ `totalAmount` da fatura** na janela de 90 dias. A causa provável são parcelas de compras antigas, encargos e saldo anterior fora da janela. A fonte da verdade para fatura fechada é o `totalAmount` da Pluggy. Rodar com `--days 365` para validar.
- **Valor bruto:** guardar o JSON original de cada transação importada (tabela `import_raw`) permite reprocessar com regras novas sem chamar a API de novo.

Ainda em aberto: (5) estabilidade do `id` das pendentes; se o `balance` da corrente inclui as caixinhas (comparar com o app do Nubank); profundidade máxima do histórico (`--days 365`); BB, quando for conectado.

### Notas de implementação do M2
- **Deduplicação dentro da mesma fonte:** `(fonte, id_externo)` único. Em arquivos, o id é prefixado
  pela conta. Sem id na fonte (CSV da fatura Nubank), usa-se uma impressão digital
  `data|valor|descrição|n-ésima ocorrência`, estável ao reimportar períodos sobrepostos. FITIDs
  repetidos dentro de um mesmo OFX são desambiguados pela ordem (`#2`).
- **Deduplicação entre fontes diferentes** (o mesmo gasto vindo de CSV e, depois, da Pluggy) **fica
  para o M3**, com uma heurística de data + valor e confirmação do usuário.
- **Categorização:** regras do usuário (prioridade crescente) > mapa `provider_category_map`
  (hierárquico, cai para o grupo pai) > sem categoria. `category_source` registra a origem, e
  `manual` nunca é sobrescrito.
- Categorias do tipo `transfer` (entre contas, pagamento de fatura, aplicação e resgate) existem para
  que relatórios de gasto (M6) as excluam.

### Notas de implementação do M3
- `ft pluggy adicionar ITEM_ID` cadastra a conexão; `ft sync` cria (ou reaproveita, por `external_id`)
  uma conta do app para cada conta da Pluggy.
- **Janela:** 365 dias no primeiro sync; depois, incremental a partir do último sync menos 35 dias,
  porque pendentes mudam por semanas.
- **Pendentes:** com o mesmo id, são atualizadas (valor, data, status). Pendentes que somem da janela
  são apagadas, e a categoria ou nota manual migra para a substituta (mesmo valor, até 5 dias de
  distância). Isso cobre as duas respostas possíveis da pergunta 5 da PoC.
- **Saldo:** numa conta nova, o saldo inicial é calculado para bater com o banco. Depois disso,
  divergências na conta corrente são **reportadas**, não escondidas. No cartão, o saldo é reajustado
  a cada sync, porque o histórico de um ano não contém a dívida anterior.
- **Datas:** transações convertidas de UTC para Brasília. Vencimento e fechamento de fatura usam a
  data como está (vêm como meia-noite UTC).
- **Validação com dados reais** (Nubank, 2026-12-17, banco descartável): 1.151 lançamentos em um ano,
  saldos batendo, 100% das compras efetivadas do cartão ligadas às 12 faturas, fechamento no dia 3 e
  vencimento no dia 10 detectados, segunda execução sem duplicatas.

### Notas de implementação do M4
- `ft` sem argumentos num terminal abre a TUI (Textual); com a saída redirecionada, mostra o saldo
  (scripts continuam funcionando). Também abre com `ft tui [--sem-sync]`.
- A TUI tem um painel lateral (anão e saldos) e três abas: Lançamentos (com filtro), Sem categoria
  (fila de revisão) e Faturas. Atalhos: `c` categoriza, `r` cria regra a partir do lançamento (e
  aplica aos sem categoria), `s` sincroniza, `/` filtra, `a` liga ou desliga a animação, `q` sai.
- **Sincronização ao abrir:** só se o último sync tiver mais de 6 h. Roda numa thread com conexão
  SQLite própria; a interface continua utilizável.
- **Mascote** (arte ASCII original, dois quadros por estado), que só reage:
  - minerando: durante o sync;
  - dormindo: depois de 2 min sem teclas;
  - preocupado: conta no vermelho, erro de sync, consentimento a ≤ 15 dias de expirar ou ≥ 20
    lançamentos sem categoria em 30 dias;
  - neutro: algum lançamento sem categoria ou nenhum dado;
  - contente: o resto.
  - A animação fica desligada com `NO_COLOR` ou `FT_SEM_ANIMACAO`.

### Notas de implementação do M5
- **Transferências:** um par de lançamentos com o mesmo `transfer_id` e uma categoria do tipo
  transferência: "Pagamento de fatura" quando o destino é um cartão, "Transferência entre
  contas" nos outros casos.
  - **Formas de criar:** `ft transferir` lança as duas pontas; `ft vincular`/`ft desvincular`
    tratam lançamentos que já existem.
  - **Vinculação automática** (`ft conciliar`, e sozinha depois de sync e importação): exige
    mesmo valor com sinal oposto, contas diferentes, até 3 dias de distância e pelo menos uma ponta
    com cara de transferência (categoria do tipo transferência, código da Pluggy 04/0506/0510, ou
    "pagamento de fatura"/"pagamento recebido" na descrição). Só vincula quando o par é único dos
    dois lados.
  - **Não mexe** em lançamentos que o usuário categorizou à mão como gasto ou receita.
  - **Dados reais:** os 19 pagamentos de fatura do ano casaram 1:1, todos no mesmo dia.
    "Valor adicionado na conta por cartão de crédito" não tem par exato e fica de fora.
- **Parcelas futuras:** não são gravadas. São derivadas da parcela mais recente de cada compra,
  agrupando por conta, `purchase_date`, total de parcelas e descrição sem o "n/N".
  - Compras cuja última parcela conhecida tem mais de 45 dias são ignoradas (antecipadas ou
    estornadas).
  - `bill_forecasts` monta as próximas faturas a partir das compras pendentes e das parcelas,
    usando o dia de fechamento: compra no dia do fechamento vai para a fatura seguinte.
- **Recorrências** (tabela `recurrences`): semanal, mensal ou anual, a cada N períodos, com
  padrão de texto e tolerância de valor (15%).
  - As ocorrências são calculadas, não gravadas. A conciliação liga o lançamento real pelo
    `recurrence_id`, com janela de 2, 8 ou 10 dias, e pode categorizar.
  - O status mostra o último pagamento, o próximo vencimento e os atrasos dos últimos 95 dias.
  - `ft recorrente sugerir` procura, nos últimos 6 meses, padrões de uma vez por mês com pelo
    menos 3 meses consecutivos até o mês passado e variação de valor de até 15%.
- **TUI:** marcadores ⇄ (transferência) e ↻ (recorrência); próximas faturas na aba Faturas;
  aba Recorrentes. O anão fica preocupado com recorrência atrasada.

### Notas de implementação do M6
- **Resumo do mês** (`ft resumo`):
  - o gasto inclui lançamentos efetivados e pendentes; estornos abatem na mesma categoria;
  - transferências (tipo `transfer` ou com `transfer_id`) nunca contam como gasto nem receita.
    O valor movido aparece à parte;
  - `--meses N` compara receitas e despesas mês a mês.
- **Orçamento** (tabela `budgets`): um limite por categoria de despesa, que vale para todo mês
  (`*`) ou só para um mês (`AAAA-MM`); o do mês vence o geral.
- **Metas** (`goals`, `goal_contributions`): o progresso vem do saldo de uma conta vinculada (por
  exemplo, a reserva) ou dos aportes manuais. Com prazo, mostra quanto guardar por mês.
- **Investimentos:** são contas do tipo `investment`, e aporte e resgate são transferências.
  `ft investimento atualizar CONTA VALOR` grava a diferença como "Rendimento" ou
  "Desvalorização" (categoria Rendimentos) e registra um `balance_snapshot`, de modo que o saldo
  continua vindo do livro-razão. As caixinhas da Pluggy (`automaticallyInvestedBalance`) aparecem
  só como informação.
- **Projeção** (`ft projecao`, aba Projeção): parte do saldo das contas líquidas (corrente,
  poupança, dinheiro) e soma, dia a dia:
  - recorrências não pagas; as atrasadas entram hoje;
  - faturas nos vencimentos: fechadas e não pagas (`card_bills`), mais as previstas (pendentes,
    parcelas e recorrências lançadas no cartão);
  - cartão sem dados do banco: o saldo devedor vence na próxima data de vencimento;
  - crédito de pagamento adiantado abate a fatura seguinte;
  - cada fatura sai da conta que pagou a anterior ou, sem histórico, da conta padrão.
- **Conciliação de recorrências:** roda também em `ft add` e a cada atualização da TUI, para que
  um pagamento lançado à mão quite a recorrência.
- **Anão preocupado** também quando o orçamento estoura ou a projeção fica negativa em 30 dias.

### Notas de implementação do M7
- **Abertura do banco** (`backup.open_db`, usada pela CLI e pela TUI):
  - se o banco existe numa versão antiga, faz backup `antes-vN`, migra e depois faz o backup
    diário (`auto`) quando o último tiver mais de 24 h;
  - uma falha de disco no backup automático não impede o uso;
  - o backup antes de migrar é obrigatório: se falhar, o app não migra.
- **Backups:** feitos pela API de backup do SQLite (cópia consistente com WAL), com permissão 600 e
  verificados com `integrity_check`.
  - Rotação avô-pai-filho, configurável (padrão: 7 diários, 4 semanais e 12 mensais); os 3
    mais novos nunca são apagados.
  - Restaurar faz antes um backup `antes-restauro` e reaplica as migrações se o backup for antigo.
- **Configuração:** `~/.config/financetracker/config.toml` (`FT_CONFIG` sobrescreve), lida com
  `tomllib`. Chaves com tipo e padrão: `backup.*`, `tui.sync_horas`, `tui.animacao` e
  `projecao.dias`. `ft config definir` valida o valor e reescreve o arquivo.
- **`ft diagnostico`:** confere versão do schema, integridade, chaves estrangeiras, permissões,
  contagens, idade do último backup, credenciais no chaveiro e estado das conexões.
- **`ft exportar`:** CSV com `;`, vírgula decimal e BOM, para o Excel ler acentos, com
  permissão 600.
- **Empacotamento:** a versão 0.7.0 instala com `uv tool install git+https://github.com/...`; o
  wheel leva as migrações. `ft --version`.
- **Contas novas do sync** recebem o apelido da conexão ("Nubank", "Cartão Nubank") em vez do
  nome comercial, que às vezes é a razão social.

### Fatura atual x saldo e gastos variáveis (pós-M7)
- **Gasto variável** de cada conta: mediana mensal dos últimos 3 meses completos, contando só o
  que não é recorrência cadastrada, parcela ou transferência; estornos abatem. A mediana ignora
  um mês atípico.
  - **Na projeção:** o variável das contas líquidas sai dia a dia a partir de amanhã. O do cartão
    entra em cada fatura, proporcional aos dias ainda abertos até o fechamento a partir de amanhã (as compras de hoje já estão na fatura), e a parte
    estimada aparece separada do valor certo.
  - **Para desligar:** `--sem-variaveis` ou `projecao.variaveis = false`.
- **`ft fatura`** (e o topo da aba Faturas): mostra a fatura aberta (a que recebe as compras de
  hoje) e a estimativa até o fechamento. Do disponível hoje, soma os recebimentos e desconta os
  fixos até o vencimento, as outras faturas antes dele e o variável estimado; daí saem o saldo
  antes e depois de pagar, com alerta se faltar dinheiro. Usa o mesmo cálculo da projeção
  (`projection.bill_outlook`).

### Painel lateral da TUI
- **Em conta:** só as contas líquidas (corrente, poupança, dinheiro). Patrimônio e investimentos
  ficam fora do painel.
- **Por cartão:** fatura atual (a aberta, que recebe as compras de hoje), fechada a pagar (se
  houver) e próximas faturas (parcelas e recorrências já assumidas). Só valores certos, via
  `projection.card_overview`.
- **Limite do ciclo** (`spending.py`): valor definido em `ft orcamento limite`, guardado em
  `settings`.
  - **Ciclo:** o da fatura aberta do cartão principal, de um fechamento ao outro; a compra no dia
    do fechamento já é do ciclo novo. Sem cartão com fechamento, vale o mês do calendário.
  - **O que a barra mede:** a fatura atual inteira (compras, parcelas e recorrentes do cartão; o
    que ainda não foi cobrado entra pelo valor cadastrado) mais os recorrentes pagos por
    transferência que ainda faltam pagar no ciclo. Os já pagos por Pix saem, como qualquer Pix.
  - **Recorrentes cíclicos:** cada recorrente de gasto (no cartão ou por transferência) entra uma
    vez por ciclo pelo valor cadastrado, como um desconto automático da fatura. Não importa o dia
    em que cai nem se já foi pago; a cobrança ligada a ele sai da parte "fatura" para não contar
    duas vezes.
  - **Pago / a pagar no ciclo:** um recorrente está pago se há cobrança ligada a ele dentro do
    ciclo ou poucos dias antes da sua ocorrência (quem paga adiantado). Pago conta pelo valor
    que saiu; a pagar, pelo valor cadastrado. `ft recorrente marcar ID [--a-pagar|--auto]`
    corrige à mão, só para o ciclo atual: um Pix do começo do ciclo que era do mês anterior, ou
    um pagamento em dinheiro sem lançamento.
  - **Fora do limite:** Pix e movimentações avulsas da conta (entradas e saídas), que serão
    tratados como gastos planejados ou avulsos.
  - **Previsão, só como referência:** para os gastos esporádicos do cartão, por categoria. Usa o
    ciclo típico (mediana dos 3 anteriores) vezes a fração que, nesses ciclos, foi gasta do dia
    de hoje em diante; é o ritmo real do ciclo, não uma reta. Sem histórico, usa os dias que
    faltam. Mostra onde o ciclo deve fechar.
  - **Ajuste de recorrências:** `ft recorrente editar` muda padrão, conta, valor e tolerância e
    refaz as ligações com o extrato.
- **Fatura aberta:** passa a somar também as compras já efetivadas no período (lançamento manual,
  OFX), não só as pendentes. Pagamentos de fatura ficam de fora, e um período cuja fatura o banco
  já informou não é somado de novo.

### Gastos e entradas planejados (migração 0006)
- **O que são:** valores pontuais cadastrados antes de acontecer (IPVA, viagem, reembolso), com
  data, conta opcional (padrão: a conta padrão), categoria e padrão de descrição opcionais.
- **Na projeção:** os pendentes entram na data prevista; os atrasados caem hoje e os do cartão
  vão para a fatura correspondente. Não mexem no limite do ciclo.
- **Reconhecimento** (na conciliação após o sync, e ao criar): procura lançamento na conta, até
  10 dias da data, com valor dentro da tolerância (15%), sem transferência ou recorrência e com
  o padrão, se houver. Liga ao planejado, que sai da projeção, e avisa no sync.
  `ft planejado desfazer` volta a pendente e não religa ao mesmo lançamento.
- **Avulsos da conta:** o limite e o painel mostram, fora da barra, quanto saiu e entrou na conta
  no ciclo, sem transferências próprias nem recorrentes.

## Roadmap

| Marco | Entrega |
|---|---|
| **M0** 🟡 | PoC Pluggy + este ADR revisado com os resultados (Nubank feito; falta a pergunta 5 e o BB) |
| **M1** ✅ | Reset da `main`; projeto `uv`; núcleo (dinheiro, modelos), SQLite + migrações; CLI `ft add/ls/saldo`; testes |
| **M2** ✅ | Categorias e regras; importação OFX/CSV com deduplicação |
| **M3** ✅ | Sincronização com a Pluggy (`ft sync`), `sync_state`, aviso de consentimento |
| **M4** ✅ | TUI: painel, lançamentos, revisão/categorização; mascote anão animado |
| **M5** ✅ | Cartão: faturas, parcelas, pagamento como transferência; recorrências e conciliação |
| **M6** ✅ | Projeção de fluxo de caixa; orçamento mensal; metas; investimentos |
| **M7** ✅ | Backup rotativo, config, polimento, empacotamento (`uv tool install`) |
