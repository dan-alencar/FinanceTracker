-- M3: sincronização com a Pluggy e faturas de cartão.

-- Conexões (items) da Pluggy: uma por banco conectado via Meu Pluggy.
CREATE TABLE pluggy_items (
    item_id            TEXT PRIMARY KEY,
    label              TEXT,
    status             TEXT,                 -- UPDATED, LOGIN_ERROR, OUTDATED...
    consent_expires_at TEXT,                 -- ISO 8601 (UTC)
    last_sync_at       TEXT,                 -- última sincronização bem-sucedida (UTC)
    last_sync_error    TEXT,
    provider_updated_at TEXT,                -- quando a Pluggy atualizou os dados do banco
    created_at         TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Saldo informado pelo banco a cada sync (conferência e caixinhas).
CREATE TABLE balance_snapshots (
    id                  INTEGER PRIMARY KEY,
    account_id          INTEGER NOT NULL REFERENCES accounts (id),
    taken_at            TEXT    NOT NULL DEFAULT (datetime('now')),
    balance_cents       INTEGER NOT NULL,     -- saldo do banco, na convenção do app
    invested_cents      INTEGER,              -- caixinhas / aplicação automática (conta corrente)
    computed_cents      INTEGER NOT NULL      -- saldo calculado pelo app no mesmo momento
);

-- Faturas de cartão (fechadas vêm da Pluggy; a aberta é calculada pelas pendentes).
CREATE TABLE card_bills (
    id             INTEGER PRIMARY KEY,
    account_id     INTEGER NOT NULL REFERENCES accounts (id),
    external_id    TEXT    UNIQUE,
    closing_date   TEXT    NOT NULL,
    due_date       TEXT    NOT NULL,
    total_cents    INTEGER NOT NULL,          -- valor a pagar (positivo)
    minimum_cents  INTEGER,
    charges_cents  INTEGER NOT NULL DEFAULT 0, -- IOF, juros, multa
    paid_cents     INTEGER NOT NULL DEFAULT 0,
    updated_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX card_bills_account_due ON card_bills (account_id, due_date);
CREATE INDEX transactions_bill ON transactions (bill_id);

-- Vínculo das contas da Pluggy com as contas do app (accounts.external_id já existe).
ALTER TABLE accounts ADD COLUMN pluggy_item_id TEXT REFERENCES pluggy_items (item_id);
