from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models.inventory import Order, OrderItem, Product
from app.schemas.order import OrderCreate
from app.services.product_service import ProductNotFoundError


class InsufficientStockError(Exception):
    pass


def create_order(db: Session, payload: OrderCreate) -> Order:
    # 1. Agrupa quantidades caso o mesmo produto apareça mais de uma vez no pedido
    quantities_by_product: dict[int, int] = {}
    for item in payload.items:
        quantities_by_product[item.product_id] = (
            quantities_by_product.get(item.product_id, 0) + item.quantity
        )

    # 2. Ordena por product_id para evitar deadlock em pedidos com múltiplos produtos
    ordered_items = sorted(quantities_by_product.items())

    try:
        order_items: list[OrderItem] = []
        total_cents = 0

        for product_id, quantity in ordered_items:
            # 3. UPDATE condicional atômico no PostgreSQL (Row Lock + checagem + baixa + preço)
            stmt = (
                update(Product)
                .where(Product.id == product_id, Product.stock_quantity >= quantity)
                .values(stock_quantity=Product.stock_quantity - quantity)
                .returning(Product.price_cents)
            )
            unit_price_cents = db.execute(stmt).scalar_one_or_none()

            if unit_price_cents is None:
                product_exists = db.scalar(select(Product.id).where(Product.id == product_id))
                if product_exists is None:
                    raise ProductNotFoundError(f"Product {product_id} not found")
                raise InsufficientStockError(
                    f"Insufficient stock for product {product_id} (requested {quantity})"
                )

            total_cents += unit_price_cents * quantity
            order_items.append(
                OrderItem(
                    product_id=product_id,
                    quantity=quantity,
                    unit_price_cents=unit_price_cents,
                )
            )

        # 4. Cria o pedido e os itens na MESMA transação ACID
        order = Order(status="CONFIRMED", total_cents=total_cents, items=order_items)
        db.add(order)
        db.commit()
        db.refresh(order)
        return order
    except Exception:
        # 5. Qualquer erro no meio desfaz TUDO (inclusive baixas de estoque já feitas nesse pedido)
        db.rollback()
        raise
