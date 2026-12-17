-- M1: contas, categorias, lançamentos e configurações.
-- Valores sempre em centavos (INTEGER). Datas em ISO 'AAAA-MM-DD'.
-- Sinal do valor: positivo = entra na conta; negativo = sai da conta.
-- No cartão de crédito, compra é negativa (aumenta a dívida) e pagamento é positivo.

CREATE TABLE accounts (
    id                    INTEGER PRIMARY KEY,
    name                  TEXT    NOT NULL,
    name_key              TEXT    NOT NULL UNIQUE,      -- nome normalizado para busca
    kind                  TEXT    NOT NULL
                          CHECK (kind IN ('checking', 'savings', 'credit_card', 'investment', 'cash')),
    institution           TEXT,
    opening_balance_cents INTEGER NOT NULL DEFAULT 0,
    closing_day           INTEGER CHECK (closing_day BETWEEN 1 AND 31),   -- só cartão
    due_day               INTEGER CHECK (due_day BETWEEN 1 AND 31),       -- só cartão
    external_id           TEXT    UNIQUE,                                 -- id na Pluggy
    archived              INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    created_at            TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE categories (
    id        INTEGER PRIMARY KEY,
    name      TEXT    NOT NULL,
    name_key  TEXT    NOT NULL UNIQUE,
    kind      TEXT    NOT NULL CHECK (kind IN ('expense', 'income')),
    parent_id INTEGER REFERENCES categories (id),
    archived  INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);

CREATE TABLE transactions (
    id               INTEGER PRIMARY KEY,
    account_id       INTEGER NOT NULL REFERENCES accounts (id),
    date             TEXT    NOT NULL CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    amount_cents     INTEGER NOT NULL CHECK (amount_cents <> 0),
    description      TEXT    NOT NULL,
    description_raw  TEXT,
    category_id      INTEGER REFERENCES categories (id),
    status           TEXT    NOT NULL DEFAULT 'posted'
                     CHECK (status IN ('pending', 'posted', 'projected')),
    source           TEXT    NOT NULL DEFAULT 'manual'
                     CHECK (source IN ('manual', 'pluggy', 'ofx', 'csv', 'recurrence')),
    external_id      TEXT,
    -- Preparados para os marcos seguintes (fatura, parcelas, transferências, recorrências):
    bill_id          INTEGER,
    installment_n    INTEGER,
    installment_total INTEGER,
    purchase_date    TEXT,
    transfer_id      TEXT,
    recurrence_id    INTEGER,
    note             TEXT,
    created_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, external_id)
);

CREATE INDEX transactions_account_date ON transactions (account_id, date);
CREATE INDEX transactions_date ON transactions (date);
CREATE INDEX transactions_category ON transactions (category_id);

CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

INSERT INTO categories (name, name_key, kind) VALUES
    ('Alimentação',        'alimentacao',        'expense'),
    ('Mercado',            'mercado',            'expense'),
    ('Transporte',         'transporte',         'expense'),
    ('Moradia',            'moradia',            'expense'),
    ('Contas e serviços',  'contas e servicos',  'expense'),
    ('Saúde',              'saude',              'expense'),
    ('Educação',           'educacao',           'expense'),
    ('Lazer',              'lazer',              'expense'),
    ('Compras',            'compras',            'expense'),
    ('Assinaturas',        'assinaturas',        'expense'),
    ('Viagem',             'viagem',             'expense'),
    ('Impostos e taxas',   'impostos e taxas',   'expense'),
    ('Outros',             'outros',             'expense'),
    ('Salário',            'salario',            'income'),
    ('Freelance',          'freelance',          'income'),
    ('Rendimentos',        'rendimentos',        'income'),
    ('Reembolso',          'reembolso',          'income'),
    ('Outras receitas',    'outras receitas',    'income');
