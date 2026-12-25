import asyncio
import os

from fastapi import FastAPI


INSTANCE_NAME = os.getenv("INSTANCE_NAME", "mock-service-1")

app = FastAPI(
    title=f"API Sentinel Mock Backend - {INSTANCE_NAME}",
    version="0.1.0",
)

PRODUCTS = [
    {"id": 1, "name": "Wireless Mouse", "price": 29.99},
    {"id": 2, "name": "Mechanical Keyboard", "price": 89.99},
    {"id": 3, "name": "USB-C Hub", "price": 49.99},
]


@app.get("/health")
async def health():
    return {"status": "healthy", "instance": INSTANCE_NAME}


@app.get("/products")
async def products():
    return {"instance": INSTANCE_NAME, "products": PRODUCTS}


@app.get("/products/{product_id}")
async def product(product_id: int):
    for item in PRODUCTS:
        if item["id"] == product_id:
            return {"instance": INSTANCE_NAME, "product": item}
    from fastapi import HTTPException

    raise HTTPException(status_code=404, detail="Product not found")


@app.get("/slow")
async def slow():
    await asyncio.sleep(float(os.getenv("SLOW_DELAY_SECONDS", "2")))
    return {"instance": INSTANCE_NAME, "status": "completed"}


@app.get("/error")
async def error():
    from fastapi import HTTPException

    raise HTTPException(status_code=500, detail="Simulated backend error")
