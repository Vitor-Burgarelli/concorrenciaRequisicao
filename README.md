# Inventory API — Controle de Concorrência e Consistência Transacional

API REST de gerenciamento de estoque desenvolvida em **Python + FastAPI + PostgreSQL**, focada em resolver dois problemas clássicos de backend: **condição de corrida (*overselling*)** e **consistência transacional (ACID)**.

## O problema resolvido

Em sistemas de pedidos, o padrão ingênuo *"ler o estoque no código → conferir com `if` → atualizar no banco"* falha sob concorrência: se duas requisições chegam no mesmo milissegundo para comprar a última unidade de um produto, ambas leem `stock_quantity = 1` e confirmam dois pedidos para um único item.

Esta API resolve o problema combinando **quatro camadas de proteção no PostgreSQL**:

1. **`UPDATE` condicional atômico:** a baixa acontece em um único comando SQL (`UPDATE products SET stock_quantity = stock_quantity - :qty WHERE id = :id AND stock_quantity >= :qty RETURNING price_cents`). O PostgreSQL aplica *Row-Level Lock* na linha afetada, coloca requisições concorrentes na fila e reavalia o saldo atualizado após o commit anterior — retornando `409 Conflict` quando o estoque acaba.
2. **Prevenção de *deadlock*:** pedidos com múltiplos produtos ordenam os `product_id`s em ordem crescente antes de adquirir locks, evitando travamento mútuo entre compras `[A, B]` e `[B, A]`.
3. **Transação ACID:** todas as baixas de estoque e a criação de `orders` + `order_items` ocorrem na mesma transação; se qualquer item falhar, o `ROLLBACK` devolve integralmente o estoque dos itens anteriores.
4. **Constraints no banco (`CheckConstraint`):** `stock_quantity >= 0`, `price_cents >= 0`, `quantity > 0` e `UNIQUE(sku)` garantem integridade física no PostgreSQL mesmo fora da aplicação.

## Stack

- **API:** FastAPI + Uvicorn + Pydantic v2
- **Banco e ORM:** PostgreSQL 16 (Docker) + SQLAlchemy 2.0 + `psycopg` (v3) + Alembic
- **Qualidade e Testes:** Pytest + `httpx` + Ruff + Pyright + GitHub Actions CI

## Arquitetura

Organização em camadas (`routes → schemas → services → models + db`) separando contrato HTTP, regras transacionais e persistência:

```text
.
├── .github/workflows/ci.yml   # Pipeline CI (Postgres + Ruff + Pyright + Alembic + Pytest)
├── alembic/                   # Migrations versionadas do PostgreSQL
├── app/
│   ├── api/routes/            # Endpoints HTTP magros (products.py, orders.py)
│   ├── core/                  # Configurações via .env (config.py)
│   ├── db/                    # Base declarativa, engine e sessão get_db()
│   ├── models/                # Modelos SQLAlchemy e CheckConstraints
│   ├── schemas/               # Contratos de entrada/saída Pydantic
│   ├── services/              # Regras de negócio, transações ACID e controle de concorrência
│   └── main.py                # Entrypoint FastAPI
├── docs/
│   └── testing-architecture.md
├── tests/
│   ├── conftest.py
│   ├── test_inventory_api.py
│   └── test_orders_concurrency.py
├── docker-compose.yml
└── pyproject.toml
```

## Endpoints

| Método | Rota | Descrição | Status Codes |
|---|---|---|---|
| `GET` | `/health` | Health check da aplicação | `200` |
| `POST` | `/products` | Cadastra um produto | `201`, `409` (SKU duplicado), `422` |
| `GET` | `/products` | Lista todos os produtos | `200` |
| `PATCH` | `/products/{product_id}/stock` | Repõe estoque atomicamente (`+quantity`) | `200`, `404`, `422` |
| `POST` | `/orders` | Cria pedido com baixa atômica de estoque | `201`, `404`, `409` (sem estoque), `422` |

## Como rodar localmente

### 1. Clone o repositório e configure o ambiente

```bash
cp .env.example .env
python -m venv .venv
source .venv/bin/activate        # no Fish shell: source .venv/bin/activate.fish
pip install -e ".[dev]"
```

*(Se a porta `5432` já estiver ocupada na sua máquina, ajuste `POSTGRES_PORT` e a porta em `DATABASE_URL` no arquivo `.env`, por exemplo para `5433`.)*

### 2. Suba o PostgreSQL e aplique as migrations

```bash
docker compose up -d
alembic upgrade head
```

### 3. Inicie a API

```bash
uvicorn app.main:app --reload
```

Acesse a documentação interativa (Swagger) em **`http://localhost:8000/docs`**.

## Como executar testes, lint e checagem de tipos

Com o container PostgreSQL rodando e as migrations aplicadas:

```bash
# Toda a suíte (13 testes contra PostgreSQL real)
pytest -v

# Apenas os testes de concorrência e prevenção de deadlock
pytest -v tests/test_orders_concurrency.py

# Lint e checagem estática de tipos
ruff check .
pyright
```

Mais detalhes sobre a estratégia de cobertura estão documentados em [`docs/testing-architecture.md`](docs/testing-architecture.md).

## Limitações conhecidas e trade-offs

- **Sem autenticação/autorização:** omitida intencionalmente para manter o foco no problema de concorrência e consistência transacional.
- **Sem reserva temporária de carrinho (*TTL*):** o estoque é baixado diretamente na confirmação do pedido (`POST /orders`), sem etapa intermediária de reserva expirável.
- **Sem *Idempotency-Key* no `POST /orders`:** um *retry* de rede do cliente após timeout pode criar um novo pedido caso ainda haja estoque.
- **Processamento síncrono no banco:** adequado para o escopo da API; cenários de altíssimo volume de escrita no mesmo SKU demandariam fila assíncrona, particionamento de estoque ou estratégias de *backpressure*.
- **Isolamento do banco de testes:** os testes limpam as tabelas via `TRUNCATE` na `DATABASE_URL` configurada; em evolução futura, recomenda-se separar uma `TEST_DATABASE_URL` dedicada.
