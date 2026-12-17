# FinanceTracker

Ferramenta de organização financeira **pessoal** (uso individual).

O projeto nasceu como um CLI em Python, virou o protótipo de SaaS gamificado
"Dwarven Guild" e agora volta ao foco de uso pessoal. O mapeamento completo de
features, requisitos e componentes está em [`docs/MAPEAMENTO.md`](docs/MAPEAMENTO.md).

## Estrutura

- `frontend/`: React + Vite (React Router, Zustand, TanStack Query, i18next).
- `backend/`: API REST em Express sobre o Supabase.
- `docs/`: schema do Supabase e documentação do projeto.

## Rodando localmente

```bash
# backend
cd backend
cp .env.example .env   # preencha com as chaves do seu projeto Supabase
npm install
npm run dev            # http://localhost:4000

# frontend (outro terminal)
cd frontend
cp .env.example .env
npm install
npm run dev            # http://localhost:5173
```

Sem as variáveis do Supabase no `frontend/.env`, o app roda em **modo demo**,
guardando os dados no `localStorage` do navegador.

O schema do banco está em `docs/supabase_schema.sql` (veja as ressalvas em
`docs/MAPEAMENTO.md`, seção 6).

## Histórico

- Versão CLI em Python (SQLite): preservada no histórico do git (commit `d19d9c3`).
- Documentos originais do conceito (PDF/LaTeX): tag `archive/develop`.
