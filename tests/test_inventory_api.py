import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.db.session import SessionLocal
from app.models.inventory import Order, Product


def test_health_check(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_create_list_and_restock_product(client: TestClient) -> None:
    created = client.post(
        "/products",
        json={
            "sku": "TEC-001",
            "name": "Teclado Mecânico",
            "price_cents": 25000,
            "stock_quantity": 2,
        },
    )
    assert created.status_code == 201
    product = created.json()
    assert product["stock_quantity"] == 2

    duplicate = client.post(
        "/products",
        json={"sku": "TEC-001", "name": "Outro", "price_cents": 1000, "stock_quantity": 1},
    )
    assert duplicate.status_code == 409

    restocked = client.patch(f"/products/{product['id']}/stock", json={"quantity": 5})
    assert restocked.status_code == 200
    assert restocked.json()["stock_quantity"] == 7

    listed = client.get("/products")
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert listed.json()[0]["stock_quantity"] == 7


def test_restock_unknown_product_returns_404(client: TestClient) -> None:
    resp = client.patch("/products/999/stock", json={"quantity": 5})
    assert resp.status_code == 404


def test_create_order_deducts_stock_and_calculates_total(client: TestClient) -> None:
    product = client.post(
        "/products",
        json={"sku": "MOU-001", "name": "Mouse", "price_cents": 12000, "stock_quantity": 5},
    ).json()

    order_resp = client.post(
        "/orders",
        json={"items": [{"product_id": product["id"], "quantity": 2}]},
    )
    assert order_resp.status_code == 201
    order = order_resp.json()
    assert order["status"] == "CONFIRMED"
    assert order["total_cents"] == 24000
    assert len(order["items"]) == 1

    with SessionLocal() as db:
        db_product = db.get(Product, product["id"])
        assert db_product is not None
        assert db_product.stock_quantity == 3


def test_create_order_aggregates_duplicate_product_items(client: TestClient) -> None:
    product = client.post(
        "/products",
        json={"sku": "DUP-001", "name": "Cabo USB-C", "price_cents": 3000, "stock_quantity": 3},
    ).json()

    # Soma 2 + 2 = 4 > estoque 3 -> deve falhar com 409 mantendo estoque intacto
    overflow = client.post(
        "/orders",
        json={
            "items": [
                {"product_id": product["id"], "quantity": 2},
                {"product_id": product["id"], "quantity": 2},
            ]
        },
    )
    assert overflow.status_code == 409

    # Soma 1 + 2 = 3 == estoque 3 -> deve consolidar em 1 OrderItem com quantity=3
    ok = client.post(
        "/orders",
        json={
            "items": [
                {"product_id": product["id"], "quantity": 1},
                {"product_id": product["id"], "quantity": 2},
            ]
        },
    )
    assert ok.status_code == 201
    order = ok.json()
    assert order["total_cents"] == 9000
    assert len(order["items"]) == 1
    assert order["items"][0]["quantity"] == 3

    with SessionLocal() as db:
        db_product = db.get(Product, product["id"])
        assert db_product is not None
        assert db_product.stock_quantity == 0


def test_order_rolls_back_first_item_when_second_item_lacks_stock(client: TestClient) -> None:
    p1 = client.post(
        "/products",
        json={"sku": "ITEM-A", "name": "Produto A", "price_cents": 5000, "stock_quantity": 5},
    ).json()
    p2 = client.post(
        "/products",
        json={"sku": "ITEM-B", "name": "Produto B", "price_cents": 8000, "stock_quantity": 1},
    ).json()

    resp = client.post(
        "/orders",
        json={
            "items": [
                {"product_id": p1["id"], "quantity": 2},
                {"product_id": p2["id"], "quantity": 2},
            ]
        },
    )
    assert resp.status_code == 409

    with SessionLocal() as db:
        db_p1 = db.get(Product, p1["id"])
        db_p2 = db.get(Product, p2["id"])
        orders_count = db.scalar(select(func.count(Order.id)))
        assert db_p1 is not None and db_p1.stock_quantity == 5
        assert db_p2 is not None and db_p2.stock_quantity == 1
        assert orders_count == 0


def test_order_unknown_product_returns_404(client: TestClient) -> None:
    resp = client.post("/orders", json={"items": [{"product_id": 999, "quantity": 1}]})
    assert resp.status_code == 404


def test_validation_rejects_invalid_payloads(client: TestClient) -> None:
    assert (
        client.post(
            "/products",
            json={"sku": "BAD", "name": "Negativo", "price_cents": -10, "stock_quantity": 1},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/products",
            json={"sku": "", "name": "Sem SKU", "price_cents": 100, "stock_quantity": 0},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/products",
            json={
                "sku": "NEG-STK",
                "name": "Estoque Neg",
                "price_cents": 100,
                "stock_quantity": -1,
            },
        ).status_code
        == 422
    )
    assert client.patch("/products/1/stock", json={"quantity": 0}).status_code == 422
    assert client.post("/orders", json={"items": []}).status_code == 422
    assert (
        client.post("/orders", json={"items": [{"product_id": 1, "quantity": 0}]}).status_code
        == 422
    )


def test_database_check_constraint_blocks_negative_stock(client: TestClient) -> None:
    product = client.post(
        "/products",
        json={"sku": "CHK-001", "name": "Trava Banco", "price_cents": 1000, "stock_quantity": 1},
    ).json()

    with SessionLocal() as db:
        with pytest.raises(IntegrityError, match="ck_products_stock_non_negative"):
            db.execute(
                update(Product).where(Product.id == product["id"]).values(stock_quantity=-1)
            )
            db.commit()
        db.rollback()
