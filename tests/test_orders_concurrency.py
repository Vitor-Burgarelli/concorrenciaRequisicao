import asyncio

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.session import SessionLocal
from app.main import app
from app.models.inventory import Order, OrderItem, Product


async def _send_concurrent_orders(payloads: list[dict[str, object]]) -> list[int]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        responses = await asyncio.gather(
            *(async_client.post("/orders", json=payload) for payload in payloads)
        )
    return [resp.status_code for resp in responses]


async def _send_concurrent_restocks(product_id: int, count: int, quantity: int) -> list[int]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        responses = await asyncio.gather(
            *(
                async_client.patch(f"/products/{product_id}/stock", json={"quantity": quantity})
                for _ in range(count)
            )
        )
    return [resp.status_code for resp in responses]


def test_concurrent_orders_for_last_unit(client: TestClient) -> None:
    product = client.post(
        "/products",
        json={"sku": "LAST-1", "name": "Última Unidade", "price_cents": 9990, "stock_quantity": 1},
    ).json()

    payloads: list[dict[str, object]] = [
        {"items": [{"product_id": product["id"], "quantity": 1}]} for _ in range(10)
    ]
    statuses = asyncio.run(_send_concurrent_orders(payloads))

    assert statuses.count(201) == 1
    assert statuses.count(409) == 9

    with SessionLocal() as db:
        db_product = db.get(Product, product["id"])
        orders_count = db.scalar(select(func.count(Order.id)))
        items_count = db.scalar(select(func.count(OrderItem.id)))
        assert db_product is not None and db_product.stock_quantity == 0
        assert orders_count == 1
        assert items_count == 1


def test_concurrent_orders_respect_limited_stock(client: TestClient) -> None:
    product = client.post(
        "/products",
        json={"sku": "LIM-3", "name": "Estoque 3", "price_cents": 5000, "stock_quantity": 3},
    ).json()

    payloads: list[dict[str, object]] = [
        {"items": [{"product_id": product["id"], "quantity": 1}]} for _ in range(10)
    ]
    statuses = asyncio.run(_send_concurrent_orders(payloads))

    assert statuses.count(201) == 3
    assert statuses.count(409) == 7

    with SessionLocal() as db:
        db_product = db.get(Product, product["id"])
        orders_count = db.scalar(select(func.count(Order.id)))
        assert db_product is not None and db_product.stock_quantity == 0
        assert orders_count == 3


def test_concurrent_multi_item_orders_do_not_deadlock(client: TestClient) -> None:
    p1 = client.post(
        "/products",
        json={"sku": "DL-A", "name": "Produto A", "price_cents": 1000, "stock_quantity": 4},
    ).json()
    p2 = client.post(
        "/products",
        json={"sku": "DL-B", "name": "Produto B", "price_cents": 2000, "stock_quantity": 4},
    ).json()

    # Metade pede [A, B], metade pede [B, A] ao mesmo tempo para testar prevenção de deadlock
    payloads: list[dict[str, object]] = [
        {
            "items": [
                {"product_id": p1["id"], "quantity": 1},
                {"product_id": p2["id"], "quantity": 1},
            ]
        }
        if i % 2 == 0
        else {
            "items": [
                {"product_id": p2["id"], "quantity": 1},
                {"product_id": p1["id"], "quantity": 1},
            ]
        }
        for i in range(8)
    ]
    statuses = asyncio.run(_send_concurrent_orders(payloads))

    assert statuses.count(201) == 4
    assert statuses.count(409) == 4

    with SessionLocal() as db:
        db_p1 = db.get(Product, p1["id"])
        db_p2 = db.get(Product, p2["id"])
        assert db_p1 is not None and db_p1.stock_quantity == 0
        assert db_p2 is not None and db_p2.stock_quantity == 0


def test_concurrent_restocks_do_not_lose_updates(client: TestClient) -> None:
    product = client.post(
        "/products",
        json={
            "sku": "RST-10",
            "name": "Reposição Paralela",
            "price_cents": 1500,
            "stock_quantity": 0,
        },
    ).json()

    statuses = asyncio.run(_send_concurrent_restocks(product["id"], count=10, quantity=1))

    assert statuses.count(200) == 10

    with SessionLocal() as db:
        db_product = db.get(Product, product["id"])
        assert db_product is not None
        assert db_product.stock_quantity == 10
