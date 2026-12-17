-- M5: recorrências (contas fixas, assinaturas, salário) e índices de transferências.

CREATE TABLE recurrences (
    id            INTEGER PRIMARY KEY,
    description   TEXT    NOT NULL,
    amount_cents  INTEGER NOT NULL CHECK (amount_cents <> 0),   -- com sinal (saída < 0)
    account_id    INTEGER REFERENCES accounts (id),             -- NULL = qualquer conta
    category_id   INTEGER REFERENCES categories (id),
    frequency     TEXT    NOT NULL DEFAULT 'monthly'
                  CHECK (frequency IN ('weekly', 'monthly', 'yearly')),
    interval      INTEGER NOT NULL DEFAULT 1 CHECK (interval >= 1),
    day           INTEGER NOT NULL,              -- dia do mês (mensal/anual) ou da semana 0=seg (semanal)
    month         INTEGER CHECK (month BETWEEN 1 AND 12),       -- só anual
    start_date    TEXT    NOT NULL,
    end_date      TEXT,
    match_pattern TEXT,                          -- trecho da descrição/contraparte (sem acento)
    tolerance_pct INTEGER NOT NULL DEFAULT 15 CHECK (tolerance_pct BETWEEN 0 AND 100),
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX transactions_transfer ON transactions (transfer_id) WHERE transfer_id IS NOT NULL;
CREATE INDEX transactions_recurrence ON transactions (recurrence_id) WHERE recurrence_id IS NOT NULL;
