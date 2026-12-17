# PoC: Meu Pluggy (Nubank + BB)

Objetivo: descobrir **o que realmente chega** das suas contas pelo Open Finance antes de
modelar o banco de dados. As perguntas que ela responde estão no ADR 0001, seção "Prova de conceito".

## 1. Conectar os bancos (uma vez)

1. Crie uma conta em **https://meu.pluggy.ai** → "Conectar Minha Conta" → **Nubank** e
   autorize no app do banco. Repita para o **Banco do Brasil**.
2. Crie uma conta em **https://dashboard.pluggy.ai** (o aviso de trial de 15 dias não afeta o uso pessoal).
3. Crie **uma aplicação** e copie o **Client ID** e o **Client Secret** (aba "Aplicação").
4. Dentro da aplicação, crie uma conexão escolhendo o conector **"MeuPluggy"** (não o banco).
   Isso cria um *item* por banco conectado. Copie os **Item IDs** (UUIDs) da lista de conexões.

## 2. Guardar as credenciais (nunca em arquivo do repositório)

Opção A, chaveiro do sistema:
```bash
pip install --user keyring
keyring set financetracker pluggy_client_id
keyring set financetracker pluggy_client_secret
```

Opção B, só para a sessão atual do terminal:
```bash
read -s PLUGGY_CLIENT_SECRET && export PLUGGY_CLIENT_SECRET
export PLUGGY_CLIENT_ID=...
```

## 3. Rodar

```bash
python3 poc/pluggy_poc.py ITEM_ID_NUBANK ITEM_ID_BB
# opções: --days 180  --sample 10  --no-dump
```

O relatório mostra contas, saldos, faturas, investimentos e a taxa de preenchimento de cada
campo relevante. As respostas brutas ficam em `~/.local/share/financetracker/poc/<data>/`
(fora do repositório, com permissão restrita). **Elas contêm dados pessoais.**

Para a pergunta 5 do ADR (PENDING → POSTED mantém o id?), rode de novo alguns dias depois e
compare os JSON das duas execuções.

## 4. Me traga

O relatório do terminal. Se preferir, troque descrições e valores por `***` antes de colar,
porque para a modelagem importam os campos, os status e as porcentagens.
