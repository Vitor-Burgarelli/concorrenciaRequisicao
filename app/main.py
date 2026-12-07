from fastapi import FastAPI

from app.api.routes import orders, products

app = FastAPI(title="Inventory API")


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(products.router)
app.include_router(orders.router)
