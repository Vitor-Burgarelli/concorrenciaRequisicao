# Arquitetura de Testes e Cobertura

Este documento descreve a estratégia de testes da **Inventory API**, o papel de cada teste planejado, como a concorrência real é exercitada e quais caminhos ainda faltam implementar para elevar a cobertura.

---

## 1. Estratégia e Tipos de Cobertura

O objetivo principal do projeto é garantir **controle de concorrência** e **consistência transacional (ACID)**. Por isso, a suíte de testes **não usa mocks de banco nem SQLite em memória** — todos os testes rodam contra um **PostgreSQL real**, onde *Row-Level Locks*, MVCC, `UPDATE ... RETURNING` e `CheckConstraint` se comportam exatamente como em produção.

A cobertura é organizada em **5 camadas complementares**:

| Camada | Ferramenta / Mecanismo | O que garante |
|---|---|---|
| **1. Contrato HTTP (Validação)** | `TestClient` + Pydantic (`422`) | Payloads malformados (preço negativo, quantidade `<= 0`, lista vazia) são bloqueados antes de tocar nos services ou no banco. |
| **2. Integração de Endpoints** | `TestClient` → Rotas → Services → PostgreSQL | Fluxo completo de cadastro, listagem, reposição de estoque, criação de pedidos e tradução de exceções de domínio para HTTP (`201`, `404`, `409`). |
| **3. Atomicidade Transacional (ACID)** | Pedidos multi-item com falha parcial | Se qualquer item falhar no meio do pedido, o `ROLLBACK` devolve todas as baixas de estoque anteriores e impede pedidos parciais. |
| **4. Concorrência Real** | `httpx.AsyncClient` + `asyncio.gather` | Requisições HTTP simultâneas abrem conexões independentes no pool do SQLAlchemy e disputam as mesmas linhas no PostgreSQL, validando *Row Lock* e prevenção de *deadlock*. |
| **5. Integridade no Banco** | SQL direto via SQLAlchemy (`IntegrityError`) | Prova que as constraints (`CHECK`, `UNIQUE`, `FOREIGN KEY`) protegem o banco mesmo fora dos fluxos normais da API. |

---

## 2. Isolamento Entre Testes (`tests/conftest.py`)

Para garantir testes determinísticos (onde a ordem de execução nunca altera o resultado), o `conftest.py` fornece duas fixtures:

1. **`clean_database` (`autouse=True`):** executa `TRUNCATE TABLE order_items, orders, products RESTART IDENTITY CASCADE` antes de cada teste, zerando dados e sequências de IDs.
2. **`client`:** entrega um `TestClient(app)` para chamadas HTTP síncronas.

### Como a concorrência real funciona nos testes
Como as rotas da API são síncronas (`def post_order(...)`), o FastAPI/Starlette despacha cada requisição para o *threadpool* interno do AnyIO. Quando o teste dispara `N` requisições em paralelo via:

```python
async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
    responses = await asyncio.gather(*(client.post("/orders", json=p) for p in payloads))
```

cada requisição roda em sua própria worker thread, chama `get_db()`, obtém uma **conexão TCP independente** do pool do SQLAlchemy e executa o `UPDATE` condicional no PostgreSQL ao mesmo tempo — reproduzindo uma condição de corrida real.

---

## 3. O Que Cada Teste Faz e Como Funciona

### A) `tests/test_inventory_api.py` (Integração, Regras de Negócio e ACID)

1. **`test_health_check`**
   - **Como:** chama `GET /health`.
   - **O que valida:** status `200` e corpo `{"status": "ok"}` (*smoke test* de inicialização e roteamento).

2. **`test_create_list_and_restock_product`**
   - **Como:** cria um produto via `POST /products`, tenta criar outro com o mesmo `sku`, repõe `+5` unidades via `PATCH /products/{id}/stock` e lista via `GET /products`.
   - **O que valida:** criação (`201`), proteção de `UNIQUE(sku)` traduzida para `409 Conflict`, soma correta de estoque na reposição e retorno consistente na listagem.

3. **`test_create_order_deducts_stock_and_calculates_total`**
   - **Como:** cria um produto (`price_cents=12000`, `stock_quantity=5`), envia `POST /orders` comprando `2` unidades e consulta a linha diretamente no PostgreSQL via `SessionLocal`.
   - **O que valida:** status `201`, `status == "CONFIRMED"`, cálculo de `total_cents == 24000` feito no servidor e estoque persistido igual a `3`.

4. **`test_order_rolls_back_first_item_when_second_item_lacks_stock`**
   - **Como:** cria Produto A (estoque `5`) e Produto B (estoque `1`), envia 1 único `POST /orders` pedindo `2` de A e `2` de B, e inspeciona as tabelas no PostgreSQL após a falha.
   - **O que valida:** resposta `409 Conflict`, estoque do Produto A intacto em `5` (prova do `ROLLBACK` atômico), Produto B em `1` e `0` registros na tabela `orders`.

5. **`test_order_unknown_product_returns_404`**
   - **Como:** envia `POST /orders` com `product_id=999` inexistente.
   - **O que valida:** o serviço distingue corretamente "produto não existe" (`404 Not Found`) de "estoque insuficiente" (`409 Conflict`), já que ambos retornam `None` no `UPDATE ... RETURNING`.

6. **`test_validation_rejects_invalid_payloads`**
   - **Como:** envia `POST /products` com `price_cents=-10` e `POST /orders` com `quantity=0`.
   - **O que valida:** status `422 Unprocessable Entity` barrado na camada Pydantic.

### B) `tests/test_orders_concurrency.py` (Concorrência Real e Prevenção de Deadlock)

7. **`test_concurrent_orders_for_last_unit`**
   - **Como:** cria um produto com `stock_quantity=1` e dispara **10 requisições `POST /orders` simultâneas** tentando comprar `1` unidade.
   - **O que valida:** exatamente `1` resposta `201 Created`, exatamente `9` respostas `409 Conflict`, `stock_quantity == 0` no banco, `1` `Order` e `1` `OrderItem` salvos.

8. **`test_concurrent_orders_respect_limited_stock`**
   - **Como:** cria um produto com `stock_quantity=3` e dispara **10 requisições simultâneas** tentando comprar `1` unidade cada.
   - **O que valida:** exatamente `3` respostas `201`, `7` respostas `409`, estoque final `0` e exatamente `3` pedidos confirmados.

9. **`test_concurrent_multi_item_orders_do_not_deadlock`**
   - **Como:** cria Produto A (estoque `4`) e Produto B (estoque `4`) e dispara **8 requisições simultâneas**, metade pedindo `[A, B]` e metade pedindo `[B, A]`.
   - **O que valida:** nenhuma transação sofre *deadlock* (graças à ordenação por `product_id` em `order_service.py`), exatamente `4` retornam `201`, `4` retornam `409` e ambos os estoques terminam em `0`.

---

## 4. O Que Faltou Implementar (Lacunas de Cobertura)

### Prioridade Alta — Caminhos já existentes no código sem teste ainda

1. **Produto repetido no mesmo pedido (`order_service.py`):**
   - O código agrupa quantidades duplicadas (`quantities_by_product`), mas ainda faltam testes para:
     - Sucesso: estoque `3`, pedido com `[{"product_id": 1, "quantity": 1}, {"product_id": 1, "quantity": 2}]` → deve baixar `3` e gerar 1 `OrderItem` consolidado com `quantity=3`.
     - Falha: estoque `3`, pedido com `[{"product_id": 1, "quantity": 2}, {"product_id": 1, "quantity": 2}]` → soma `4 > 3`, deve retornar `409` e manter estoque `3`.

2. **Reposição de estoque em casos de erro (`routes/products.py`):**
   - `PATCH /products/999/stock` → validar que o `except ProductNotFoundError` devolve `404 Not Found`.
   - `PATCH /products/{id}/stock` com `{"quantity": 0}` ou `{"quantity": -5}` → validar `422 Unprocessable Entity`.

3. **Validações adicionais de entrada nos schemas (`schemas/`):**
   - `POST /orders` com `{"items": []}` (`min_length=1`) → `422`.
   - `POST /products` com `sku=""`, `name=""` ou `stock_quantity=-1` → `422`.

4. **Concorrência na reposição de estoque (`restock_product`):**
   - Disparar 10 requisições simultâneas de `PATCH /products/{id}/stock` somando `+1` e validar que o estoque final sobe exatamente `+10`, provando ausência de *Lost Update*.

5. **Validação direta da `CheckConstraint` no PostgreSQL:**
   - Executar um `UPDATE products SET stock_quantity = -1` direto via SQLAlchemy e confirmar que o PostgreSQL levanta `IntegrityError` (`ck_products_stock_non_negative`), provando a última linha de defesa no banco.

### Prioridade Média — Evoluções recomendadas para maturidade

6. **Concorrência mista (compras + reposições simultâneas):**
   - Misturar `POST /orders` e `PATCH /products/{id}/stock` no mesmo `asyncio.gather` e conferir a invariante: `estoque_final == estoque_inicial + total_reposto - total_vendido`.

7. **Simulação de falha inesperada durante a transação:**
   - Usar `monkeypatch` para forçar erro ao persistir `Order` depois da baixa de estoque e comprovar que `db.rollback()` restaura o estoque mesmo em falhas inesperadas.

8. **Banco de dados isolado para testes:**
   - Configurar uma `TEST_DATABASE_URL` dedicada (ou banco `inventory_test_db` separado no mesmo container Postgres) para que rodar `pytest` nunca apague dados manuais criados no banco de desenvolvimento.

9. **Relatório automático de cobertura (`pytest-cov`):**
   - Adicionar `pytest-cov` nas dependências `dev` e rodar `pytest --cov=app --cov-report=term-missing` no CI para visualizar exatamente quais linhas e *branches* ficaram sem cobertura.

10. **Teste de concorrência multi-processo / carga:**
    - Rodar o servidor com múltiplos workers (`uvicorn app.main:app --workers 4`) e disparar rajadas de requisições externas (ex.: script `httpx` ou `k6`/`Locust`) para provar que o controle de concorrência funciona também entre processos independentes.
