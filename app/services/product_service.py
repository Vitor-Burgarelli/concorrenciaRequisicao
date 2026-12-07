from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.inventory import Product
from app.schemas.product import ProductCreate, StockRestock


class DuplicateSkuError(Exception):
    pass


class ProductNotFoundError(Exception):
    pass


def create_product(db: Session, payload: ProductCreate) -> Product:
    product = Product(
        sku=payload.sku,
        name=payload.name,
        price_cents=payload.price_cents,
        stock_quantity=payload.stock_quantity,
    )
    db.add(product)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DuplicateSkuError(f"Product with sku '{payload.sku}' already exists") from exc

    db.refresh(product)
    return product


def list_products(db: Session) -> list[Product]:
    stmt = select(Product).order_by(Product.id)
    return list(db.scalars(stmt).all())


def restock_product(db: Session, product_id: int, payload: StockRestock) -> Product:
    stmt = (
        update(Product)
        .where(Product.id == product_id)
        .values(stock_quantity=Product.stock_quantity + payload.quantity)
        .returning(Product)
    )
    product = db.scalars(stmt).first()
    if product is None:
        db.rollback()
        raise ProductNotFoundError(f"Product {product_id} not found")

    db.commit()
    db.refresh(product)
    return product
