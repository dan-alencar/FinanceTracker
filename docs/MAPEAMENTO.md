# Mapeamento do FinanceTracker: features, requisitos e componentes

> Levantamento feito em 2026-12-17, sobre a `main` anterior à reescrita do histórico (merge do PR #7), para orientar a
> mudança de escopo: **de protótipo de SaaS para ferramenta de uso pessoal**.

## 1. Linha do tempo: as três encarnações do projeto

| Fase | Onde está | O que era |
|---|---|---|
| **1. CLI Python** (2025) | histórico do git, commit `e3d22ee` | App de terminal com SQLite. Usuários locais com "chave de segurança" derivada de uma imagem, saldo único (consultar, definir, somar, subtrair) e formatação em BRL. O menu já previa **renda mensal, parcelamentos, pagamentos mensais recorrentes e investimentos**, mas nada disso chegou a ser implementado. |
| **2. Spec SaaS "Dwarven Guild"** (jan/2026) | `init.sh` (removido; está no histórico) e PDF/LaTeX na tag `archive/develop` | PRD de um app gamificado para jovens de 16 a 25 anos: RF01 a RF07 (login com e-mail e Google, avatar, transações em 6 categorias, dashboard gamificado, missões com no máximo 3 ativas, loja com 10 cosméticos, "Conselheiro" Mágico de Oz), além de analytics de eventos. |
| **3. MVP React + Express + Supabase** (jan/2026, PRs #1 a #7) | `main` atual | Implementação parcial da spec feita com Codex. Mistura um núcleo financeiro real (contas, ledger, RPCs atômicas) com várias telas que só usam dados *mock* em memória. |

## 2. Inventário de features (estado real)

Legenda de estado:
- ✅ **Real**: persiste no Supabase (ou no modo demo, em localStorage).
- 🟡 **Mock**: lê e escreve só no store Zustand em memória, com dados de exemplo fixos; **some ao recarregar a página**.
- 🔴 **Quebrado ou inerte**: botão sem ação, rota inexistente ou endpoint que nunca é chamado.

| # | Feature | Frontend | Backend / DB | Estado |
|---|---|---|---|---|
| F1 | Login/cadastro por e-mail e senha | `pages/Login.jsx`, `ProtectedRoute.jsx` | Supabase Auth + trigger `handle_new_user` | ✅ (com bugs, ver §6) |
| F2 | Modo demo (multiusuário no localStorage) | `lib/apiClient.js` (`demoApiFetch`), `Login.jsx` | — | ✅ |
| F3 | Logout | `Navigation.jsx` | — | ✅ |
| F4 | Saldo inicial (onboarding) | `pages/Onboarding.jsx` | `POST /avatar`, `POST /api/finance/initialize` → `rpc_initialize_accounts` | ✅ |
| F5 | Contas Carteira (checking) e Cofre (savings) | `Dashboard.jsx` | tabelas `accounts`, `balances` | ✅ |
| F6 | Lançar receita/despesa (valor, data, categoria, nota) | `pages/Transactions.jsx` | `POST /api/finance/income\|expense` → RPCs com ledger | ✅ |
| F7 | Idempotência de lançamentos (`client_generated_id`) | `Transactions.jsx`, `Missions.jsx` | índice único parcial | ✅ |
| F8 | Livro-razão (`ledger_entries`) | — | RPCs | ✅ |
| F9 | Resumo (saldos, últimas 10 transações, metas) | `Dashboard.jsx`, `Transactions.jsx` | `GET /api/finance/summary` | ✅ |
| F10 | Metas de poupança ("Missões"): criar, depositar, concluir | `pages/Missions.jsx` | `/missions`, `rpc_deposit_to_savings`, `mission_contributions` | ✅ |
| F11 | Saque do cofre | — (sem UI) | `rpc_withdraw_from_savings` | 🔴 sem tela |
| F12 | Listar transações por período | — (sem UI) | `GET /transactions?from&to` | 🔴 sem tela |
| F13 | Orçamento mensal por categoria ("Quests") + alertas 80%/100% | `pages/Budgets.jsx`, store | `/budgets/*` | 🟡 a UI usa o mock; o backend lê a coluna legada `amount` |
| F14 | Insights (gasto por categoria em 7 e 30 dias) | `pages/Insights.jsx` | `GET /stats/summary` | 🟡 a UI usa o mock |
| F15 | XP, nível, streak e "saúde financeira" | `Dashboard.jsx`, store | `services/gameState.js`, só via `POST /transactions` | 🟡/🔴 a UI nunca chama `POST /transactions` |
| F16 | Ouro (moeda virtual) | store | `game_state.gold` | 🟡 |
| F17 | Conquistas e títulos | `pages/Achievements.jsx` | `/achievements`, `services/achievements.js` | 🟡 |
| F18 | Loja de cosméticos | `pages/Shop.jsx` | `/shop/*` | 🟡 |
| F19 | Inventário/equipamento (loadout) | `Shop.jsx`, `Dashboard.jsx` | `/inventory`, `/loadout`, `/equip` | 🟡 |
| F20 | Avatar (classes, aparências, camadas SVG) | `AvatarRenderer.jsx`, `public/assets/**` | `profiles.class_key/appearance_id` | 🟡 a seleção no onboarding não é interativa |
| F21 | Inbox do Conselheiro | `pages/Inbox.jsx` | `/counselor/messages*` | 🟡 |
| F22 | Painel admin do Conselheiro | `pages/AdminCounselor.jsx` | `POST /admin/counselor/send` (`x-admin-key`) | 🔴 usuários mock, botão sem ação |
| F23 | Analytics de eventos | — | `POST /events` | 🔴 nunca é chamado |
| F24 | Modo discreto (desliga animações) | `App.jsx`, `Dashboard.jsx` | — | ✅ só local |
| F25 | Som | `Transactions.jsx` | — | 🔴 o toggle não toca nada |
| F26 | Animações ("clink", toast) | `Transactions.jsx`, `Missions.jsx` | — | ✅ |
| F27 | i18n en/pt-BR + seletor de idioma | `i18n/`, `LanguageToggle.jsx` | — | ✅ (categorias ficam em inglês) |
| F28 | Fuso horário do usuário | store, `dateUtils` | `profiles.timezone` | 🟡 fixo em `America/Sao_Paulo` |

## 3. Requisitos funcionais (escopo pessoal)

Abaixo, a proposta de requisitos para o novo escopo, indicando de onde cada um
vem e o quanto já existe hoje.

| ID | Requisito | Origem | Cobertura atual |
|---|---|---|---|
| **RF01** | Registrar receitas e despesas com valor, data, categoria e descrição | MVP F6 | ✅ |
| **RF02** | Editar e excluir lançamentos | novo | ❌ |
| **RF03** | Consultar o histórico com filtro por período, categoria e tipo | MVP F12 | backend ✅, UI ❌ |
| **RF04** | Ver o saldo atual por conta | MVP F5/F9, CLI | ✅ |
| **RF05** | Ter contas configuráveis (corrente, poupança, cartão, carteira...), não só as duas fixas | evolução de F5 | parcial |
| **RF06** | Definir e acompanhar metas de poupança com aportes e resgates | MVP F10/F11 | aporte ✅, resgate só no backend |
| **RF07** | Definir orçamento mensal por categoria e ver o progresso contra os gastos reais | MVP F13 | 🟡 refazer a ligação com os dados reais |
| **RF08** | Ver um resumo mensal: entradas × saídas, gasto por categoria e evolução | MVP F14 | 🟡 |
| **RF09** | Cadastrar despesas e receitas recorrentes (salário, assinaturas, contas fixas) | CLI (menu) | ❌ |
| **RF10** | Controlar parcelamentos (compra em N vezes, parcelas futuras) | CLI (menu) | ❌ |
| **RF11** | Registrar investimentos e acompanhar o saldo aplicado | CLI (menu) | ❌ |
| **RF12** | Gerenciar as próprias categorias (criar, renomear, desativar) | novo; hoje há 6 categorias fixas | ❌ |
| **RF13** | Exportar e importar dados (CSV/JSON) | novo | ❌ |
| **RF14** | Autenticar o único usuário (proteger o acesso) | MVP F1 | ✅ (superdimensionado) |

RF09 a RF11 vêm do plano original do CLI e são justamente o que mais pesa numa
organização financeira pessoal no Brasil (cartão parcelado, assinaturas, salário).

## 4. Requisitos não funcionais

| ID | Requisito | Situação atual |
|---|---|---|
| **RNF01: Segurança** | Nenhum segredo no repositório; o acesso aos dados se limita ao dono | ❌ `service_role` key exposta em repo público; rotas com `x-user-id` (ver §6) |
| **RNF02: Integridade** | Valores em centavos (inteiro); saldo derivado de um ledger; operações atômicas | ✅ nas RPCs novas; ❌ colunas legadas `amount numeric` coexistindo |
| **RNF03: Idempotência** | Reenvio de um lançamento não duplica o registro | ✅ `client_generated_id` |
| **RNF04: Privacidade e posse dos dados** | Dados sob controle do usuário, com backup e exportação | parcial (Supabase próprio; sem export) |
| **RNF05: Localização** | pt-BR, BRL (`R$ 1.234,56`), datas `dd/mm/aaaa`, fuso de São Paulo | parcial: valores com `toFixed(2)`, categorias em inglês |
| **RNF06: Usabilidade** | Lançar uma despesa em menos de 10 s, inclusive pelo celular (responsivo/PWA) | parcial |
| **RNF07: Simplicidade e manutenção** | Pouca infraestrutura, poucas dependências, código sem duplicação | ❌ backend + Supabase + 2 dateUtils duplicados + mock paralelo |
| **RNF08: Testabilidade** | Testes das regras de saldo, orçamento e recorrência | ❌ nenhum teste nem lint |
| **RNF09: Disponibilidade** | Funcionar mesmo sem servidor próprio rodando | ❌ depende do Express local |

## 5. Classificação dos componentes

### 5.1 Essenciais (núcleo financeiro: manter e consertar)

| Componente | Arquivos |
|---|---|
| Schema de contas, saldos, transações, ledger, metas e contribuições + RPCs atômicas | `docs/supabase_schema.sql` (a partir de "Profile adjustments for finance/auth") |
| API financeira | `backend/src/index.js`: `/me`, `/api/finance/*`, `/transactions` (GET), `/missions*` |
| Orçamentos e estatísticas (lógica a aproveitar, mas a ligação precisa ser refeita) | `backend/src/routes/budgets.js`, `routes/stats.js` |
| Cliente da API + autenticação | `frontend/src/lib/apiClient.js`, `lib/supabaseClient.js`, `components/ProtectedRoute.jsx`, `pages/Login.jsx` |
| Telas financeiras | `pages/Transactions.jsx`, `pages/Missions.jsx`, `pages/Budgets.jsx`, `pages/Insights.jsx`, parte financeira de `pages/Dashboard.jsx`, passo de saldo inicial de `pages/Onboarding.jsx` |
| Utilitários de data/mês | `frontend/src/lib/dateUtils.js`, `backend/src/services/dateUtils.js` (unificar) |
| Roteamento e bootstrap | `main.jsx`, `App.jsx`, `vite.config.js` |

### 5.2 Estéticos (aparência e motivação: opcionais, manter se agradarem)

| Componente | Arquivos | Observação |
|---|---|---|
| Design system leve | `components/Card.jsx`, `ProgressBar.jsx`, `CategoryIcon.jsx`, `styles/*.css` | Base visual útil, vale manter |
| Tema "anão" (Carteira = *Pouch*, Cofre = *Vault*, "Guild Hall", "Quests") | textos em `i18n/locales/*.json` | Questão de gosto |
| Animações e modo discreto | `Transactions.jsx` (clink), `Missions.jsx` (toast), `App.jsx` | Baratos de manter |
| Gamificação leve: streak de dias com lançamento, XP e nível | `services/gameState.js`, partes do store e do Dashboard | Pode ajudar no hábito; hoje não está ligada aos lançamentos reais |
| Conquistas | `pages/Achievements.jsx`, `services/achievements.js`, `routes/achievements.js` | Só faz sentido se a gamificação ficar |

### 5.3 Supérfluos (feitos para o SaaS; candidatos a remoção)

| Componente | Arquivos | Por quê |
|---|---|---|
| Loja, ouro, inventário, equipamento, compras | `pages/Shop.jsx`, `routes/inventory.js`, `/shop/*`, tabelas `shop_items`, `purchases`, `inventory`, `equipment`, `game_state.gold` | Economia virtual pensada para engajar adolescentes |
| Avatar (classes, aparências, camadas) | `components/AvatarRenderer.jsx`, `public/assets/avatars/**`, `public/assets/items/**`, `data/gameData.js` (classes, appearances, shopItems), `POST /avatar` | Personagem sem função financeira |
| Conselheiro (inbox + admin Mágico de Oz) | `pages/Inbox.jsx`, `pages/AdminCounselor.jsx`, `/counselor/*`, `/admin/*`, `ADMIN_API_KEY`, tabela `counselor_messages` | Um operador mandando dicas a usuários; não existe com um único usuário |
| Analytics de eventos | `POST /events`, tabela `events` | Métrica de produto |
| Modo demo multiusuário | `demoApiFetch` + usuários em `localStorage` em `apiClient.js` e `Login.jsx` | Só serve para demonstração; para uso pessoal, um modo *offline/local* real seria outra coisa |
| Store mock com dados fictícios | `store/useGameStore.js` (perfil "Aria", transações, orçamentos, missões etc.) | Cria uma segunda fonte de verdade que esconde o que é real |
| Regra "máx. 3 missões ativas" | `POST /missions`, store | Regra de game design, não de finanças |
| Seletor de idioma / inglês | `LanguageToggle.jsx`, `locales/en.json` | Com um usuário só, basta pt-BR |
| Toggle de som | `Transactions.jsx`, store | Não faz nada |
| Pitch de marketing no login | `Login.jsx` (cartão "pitch") | Página de venda |
| Login social (Google) da spec | (não implementado) | Desnecessário |

## 6. Problemas encontrados

### Críticos (segurança)
1. **Chave `service_role` do Supabase exposta em repositório público**: estava em
   `backend/.env` **e** em `backend/.env.example` (commits "funcionando" e "Setting up"; removida do histórico na higienização, ver §7).
   Essa chave ignora o RLS e dá acesso total ao banco. **É preciso rotacioná-la no
   painel do Supabase.** Apagar os arquivos não basta, porque eles continuam no histórico.
2. **Rotas que confiam no header `x-user-id`** (`/budgets`, `/inventory`, `/loadout`,
   `/equip`, `/stats`, `/achievements`) usam o cliente `service_role`. Qualquer
   pessoa que chame a API consegue ler e escrever dados de qualquer usuário.
3. `POST /events` grava com `service_role` sem autenticação. O CORS está aberto (`cors()`).
4. **RLS ausente** em `game_state`, `budgets`, `budget_awards`, `shop_items`, `purchases`,
   `inventory`, `equipment`, `achievements`, `user_achievements`, `counselor_messages` e `events`.

### Schema
5. `create policy if not exists` **não é SQL válido no Postgres**: o script quebra ao chegar nas políticas.
6. Colunas duplicadas e legadas: `transactions.amount numeric` + `amount_cents`;
   `missions.target_amount/current_amount` + `target_cents/saved_cents`;
   `profiles.class` + `class_key`; `starting_balance` + `starting_balance_cents`.
7. `transactions.occurred_at` foi criada como `date` e o `add column if not exists ... timestamptz`
   não faz nada. A coluna continua `date`, e as RPCs gravam `timestamptz` nela.
8. `budgets.js` e `stats.js` somam `tx.amount` (legado), mas as RPCs só preenchem
   `amount_cents`. Por isso orçamento e estatísticas sempre retornam 0. Elas também somam receitas como gasto.
9. `rpc_withdraw_from_savings` não verifica se o cofre tem saldo. As RPCs `security definer` não fixam `search_path`.
10. `rpc_deposit_to_savings` não confere se a missão pertence ao usuário antes de inserir em `mission_contributions`.

### Frontend
11. O login redireciona para `/dashboard`, **rota que não existe** (o dashboard é `/`).
12. `isProfileComplete` é sempre verdadeiro, porque o store já nasce com o perfil "Aria". Assim, o onboarding nunca é forçado.
13. Budgets, Insights, Achievements, Shop, Inbox e boa parte do Dashboard leem o store mock, não a API.
14. A seleção de classe e aparência no onboarding é só uma lista; o botão do passo 4 e o "Enviar" do admin não fazem nada.
15. Valores misturam reais e centavos e são exibidos sem formatação BRL.
16. O `frontend/.env` local usa `VITE_API_BASE_URL`, mas o código lê `VITE_API_URL`. Funciona por acaso, graças ao valor padrão.
17. O bundle passa de 500 kB (aviso do Vite). Não há testes nem lint.

### Backend
18. Nenhum endpoint da UI concede XP/streak: só `POST /transactions` faz isso, e a UI usa `/api/finance/income|expense`.
19. `index.js` tem 680 linhas, com o padrão auth + try/erro repetido em cada rota.

## 7. Limpeza executada nesta etapa

Branch `chore/limpeza-escopo-pessoal`, integrada à `main` via fast-forward:
- `.gitignore` criado (`node_modules/`, `.env`, `dist/`, `.idea/`...).
- Removidos do controle de versão: `backend/node_modules` e `frontend/node_modules`
  (cerca de 5.300 arquivos), `backend/.env`, `frontend/.env` e `.idea/` (config do PyCharm da era Python).
  Os arquivos continuam no disco.
- `.env.example` com placeholders no lugar das chaves reais.
- `init.sh` removido: era o gerador de um scaffold com outra estrutura
  (`apps/web`, `apps/api`). A spec que ele contém está resumida na §1 e preservada no histórico.
- README reescrito para o novo escopo.

Higienização do histórico (reescrito com `git filter-repo` e enviado com force-push):
- Saíram de **todos** os commits: `backend/.env`, `frontend/.env`, `node_modules/`,
  `.idea/`, `__pycache__/*.pyc` e os bancos SQLite (`*.db`) da era Python.
- As duas chaves JWT do Supabase (anon e `service_role`) foram trocadas por `REMOVIDO` em todo o histórico.
- O `.git` caiu de cerca de 16 MB para cerca de 600 KB.
- Ressalva: o GitHub mantém refs somente leitura dos PRs (`refs/pull/1..7/head`) com os commits antigos.
  Elas só somem a pedido ao suporte do GitHub. Por isso a **rotação da chave continua obrigatória**.
- Backup pré-reescrita: `~/Documents/GitHub/FinanceTracker-backup-2026-12-17.bundle` (contém os segredos; fica só local).

Branches remotas:
- As 8 branches `codex/*` já integradas à `main` foram apagadas.
- `develop` (conteúdo não integrado: PDFs do conceito, `.tex` e PROMPT da spec)
  virou a tag `archive/develop` antes de ser apagada.

## 8. Decisões para a próxima etapa

1. **Arquitetura**: manter Supabase + Express, ou simplificar? Para um usuário só, há
   duas opções boas: (a) **só Supabase**, com o frontend chamando as RPCs direto e o RLS
   protegendo os dados, o que elimina o backend Express; ou (b) **app local** (SQLite/IndexedDB,
   PWA) sem servidor nenhum.
2. **Gamificação**: remover tudo o que é supérfluo e decidir se streak, XP e conquistas
   ficam como camada estética.
3. **Schema**: reescrever como migrations limpas (sem colunas legadas, RLS em tudo,
   políticas válidas) em vez de remendar o `supabase_schema.sql`.
4. **Prioridade de features**: RF02 (editar/excluir), RF07/RF08 ligados aos dados reais
   e RF09/RF10 (recorrências e parcelamentos).
