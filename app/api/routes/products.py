from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.product import ProductCreate, ProductResponse, StockRestock
from app.services.product_service import (
    DuplicateSkuError,
    ProductNotFoundError,
    create_product,
    list_products,
    restock_product,
)

router = APIRouter(prefix="/products", tags=["products"])
DbSession = Annotated[Session, Depends(get_db)]


@router.post("", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def post_product(payload: ProductCreate, db: DbSession):
    try:
        return create_product(db=db, payload=payload)
    except DuplicateSkuError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.get("", response_model=list[ProductResponse])
def get_products(db: DbSession):
    return list_products(db=db)


@router.patch("/{product_id}/stock", response_model=ProductResponse)
def patch_product_stock(product_id: int, payload: StockRestock, db: DbSession):
    try:
        return restock_product(db=db, product_id=product_id, payload=payload)
    except ProductNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
