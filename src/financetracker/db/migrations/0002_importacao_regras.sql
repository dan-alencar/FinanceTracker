-- M2: categorias de transferência, regras de categorização, importação de extratos.

-- 1) Categorias passam a ter o tipo 'transfer' (não contam como gasto nem receita).
--    SQLite não altera CHECK: recria a tabela (o runner desliga as FKs durante a migração).
CREATE TABLE categories_new (
    id        INTEGER PRIMARY KEY,
    name      TEXT    NOT NULL,
    name_key  TEXT    NOT NULL UNIQUE,
    kind      TEXT    NOT NULL CHECK (kind IN ('expense', 'income', 'transfer')),
    parent_id INTEGER REFERENCES categories (id),
    archived  INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
);
INSERT INTO categories_new SELECT id, name, name_key, kind, parent_id, archived FROM categories;
DROP TABLE categories;
ALTER TABLE categories_new RENAME TO categories;

INSERT INTO categories (name, name_key, kind) VALUES
    ('Transferência entre contas', 'transferencia entre contas', 'transfer'),
    ('Pagamento de fatura',        'pagamento de fatura',        'transfer'),
    ('Aplicação e resgate',        'aplicacao e resgate',        'transfer');

-- 2) Novos campos dos lançamentos.
ALTER TABLE transactions ADD COLUMN category_source TEXT NOT NULL DEFAULT 'none'
    CHECK (category_source IN ('none', 'manual', 'rule', 'provider'));
ALTER TABLE transactions ADD COLUMN counterparty TEXT;          -- pagador/recebedor (PIX, TED)
ALTER TABLE transactions ADD COLUMN mcc TEXT;                   -- código do estabelecimento (cartão)
ALTER TABLE transactions ADD COLUMN provider_category TEXT;     -- código da categoria no provedor
ALTER TABLE transactions ADD COLUMN original_amount_cents INTEGER;
ALTER TABLE transactions ADD COLUMN original_currency TEXT;
ALTER TABLE transactions ADD COLUMN card_last4 TEXT;
ALTER TABLE transactions ADD COLUMN import_batch_id INTEGER REFERENCES import_batches (id);

UPDATE transactions SET category_source = 'manual' WHERE category_id IS NOT NULL;

-- 3) Regras de categorização. Menor prioridade vence; empate: a mais recente.
CREATE TABLE rules (
    id          INTEGER PRIMARY KEY,
    field       TEXT    NOT NULL DEFAULT 'description'
                CHECK (field IN ('description', 'counterparty', 'mcc')),
    match_type  TEXT    NOT NULL DEFAULT 'contains' CHECK (match_type IN ('contains', 'regex')),
    pattern     TEXT    NOT NULL,
    direction   TEXT    NOT NULL DEFAULT 'any' CHECK (direction IN ('any', 'in', 'out')),
    account_id  INTEGER REFERENCES accounts (id),
    category_id INTEGER NOT NULL REFERENCES categories (id),
    priority    INTEGER NOT NULL DEFAULT 100,
    hits        INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- 4) Lotes de importação e payload bruto (permite reprocessar sem baixar de novo).
CREATE TABLE import_batches (
    id          INTEGER PRIMARY KEY,
    source      TEXT    NOT NULL,
    format      TEXT    NOT NULL,
    filename    TEXT,
    account_id  INTEGER NOT NULL REFERENCES accounts (id),
    total       INTEGER NOT NULL DEFAULT 0,
    inserted    INTEGER NOT NULL DEFAULT 0,
    duplicates  INTEGER NOT NULL DEFAULT 0,
    imported_at TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE import_raw (
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    payload     TEXT NOT NULL,           -- JSON
    fetched_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (source, external_id)
);

-- 5) Tradução das categorias do provedor (Pluggy) para as nossas.
--    Códigos são hierárquicos (19 > 1905 > 19050001); sem mapeamento exato, vale o do grupo.
--    category_id NULL = "não sei" (fica sem categoria, para regra ou revisão manual).
CREATE TABLE provider_category_map (
    provider    TEXT NOT NULL,
    code        TEXT NOT NULL,
    name        TEXT NOT NULL,
    category_id INTEGER REFERENCES categories (id),
    PRIMARY KEY (provider, code)
);

INSERT INTO provider_category_map (provider, code, name, category_id)
SELECT 'pluggy', m.code, m.name, c.id
FROM (
              SELECT '01000000' AS code, 'Income' AS name, 'outras receitas' AS cat
    UNION ALL SELECT '04000000', 'Same person transfer',        'transferencia entre contas'
    UNION ALL SELECT '05000000', 'Transfers',                   NULL
    UNION ALL SELECT '05060000', 'Transfer - Internal',         'transferencia entre contas'
    UNION ALL SELECT '05070000', 'Transfer - PIX',              NULL
    UNION ALL SELECT '05100000', 'Credit card payment',         'pagamento de fatura'
    UNION ALL SELECT '07000000', 'Services',                    'contas e servicos'
    UNION ALL SELECT '07010000', 'Telecommunications',          'contas e servicos'
    UNION ALL SELECT '07020000', 'Education',                   'educacao'
    UNION ALL SELECT '07030000', 'Wellness and fitness',        'saude'
    UNION ALL SELECT '07040000', 'Tickets',                     'lazer'
    UNION ALL SELECT '08000000', 'Shopping',                    'compras'
    UNION ALL SELECT '08060000', 'Bookstore',                   'educacao'
    UNION ALL SELECT '09000000', 'Digital services',            'assinaturas'
    UNION ALL SELECT '09010000', 'Gaming',                      'lazer'
    UNION ALL SELECT '10000000', 'Groceries',                   'mercado'
    UNION ALL SELECT '11000000', 'Food and drinks',             'alimentacao'
    UNION ALL SELECT '12000000', 'Travel',                      'viagem'
    UNION ALL SELECT '13000000', 'Donations',                   'outros'
    UNION ALL SELECT '15000000', 'Taxes',                       'impostos e taxas'
    UNION ALL SELECT '18000000', 'Healthcare',                  'saude'
    UNION ALL SELECT '19000000', 'Transportation',              'transporte'
    UNION ALL SELECT '200300000', 'Health insurance',           'saude'
    UNION ALL SELECT '21000000', 'Leisure',                     'lazer'
) AS m
LEFT JOIN categories c ON c.name_key = m.cat;
