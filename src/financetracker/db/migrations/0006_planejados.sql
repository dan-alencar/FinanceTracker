-- Gastos e entradas planejados: pontuais, cadastrados antes de acontecer.

CREATE TABLE planned (
    id             INTEGER PRIMARY KEY,
    description    TEXT    NOT NULL,
    amount_cents   INTEGER NOT NULL CHECK (amount_cents <> 0),  -- negativo = gasto
    due_date       TEXT    NOT NULL,
    account_id     INTEGER REFERENCES accounts (id),           -- NULL = conta padrão
    category_id    INTEGER REFERENCES categories (id),
    match_pattern  TEXT,                                       -- NULL = só pelo valor
    tolerance_pct  INTEGER NOT NULL DEFAULT 15,
    transaction_id INTEGER REFERENCES transactions (id) ON DELETE SET NULL,
    done           INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
    created_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX planned_open ON planned (done, due_date);
