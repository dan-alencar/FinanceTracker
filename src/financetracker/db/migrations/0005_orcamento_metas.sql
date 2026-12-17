-- M6: orçamento por categoria e metas de economia.

CREATE TABLE budgets (
    id          INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories (id),
    month       TEXT    NOT NULL DEFAULT '*',   -- 'AAAA-MM' ou '*' (todo mês)
    limit_cents INTEGER NOT NULL CHECK (limit_cents > 0),
    UNIQUE (category_id, month)
);

CREATE TABLE goals (
    id           INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL,
    name_key     TEXT    NOT NULL UNIQUE,
    target_cents INTEGER NOT NULL CHECK (target_cents > 0),
    deadline     TEXT,
    account_id   INTEGER REFERENCES accounts (id),  -- progresso = saldo da conta (ex.: reserva)
    archived     INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    created_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE goal_contributions (
    id           INTEGER PRIMARY KEY,
    goal_id      INTEGER NOT NULL REFERENCES goals (id) ON DELETE CASCADE,
    date         TEXT    NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    note         TEXT
);
