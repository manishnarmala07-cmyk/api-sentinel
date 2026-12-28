import asyncio
import os

from fastapi import FastAPI, Request, Response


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
INVOCATION_COUNT = 0


@app.get("/health")
async def health(response: Response):
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    return {"status": "healthy", "instance": INSTANCE_NAME}


@app.get("/products")
async def products(request: Request, response: Response):
    global INVOCATION_COUNT
    INVOCATION_COUNT += 1
    delay_seconds = float(os.getenv("MOCK_RESPONSE_DELAY_SECONDS", "0"))
    await asyncio.sleep(delay_seconds)
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    return {
        "instance": INSTANCE_NAME,
        "products": PRODUCTS,
        "query": dict(request.query_params),
        "invocation_count": INVOCATION_COUNT,
    }


@app.get("/invocations")
async def invocations(response: Response):
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    return {"instance": INSTANCE_NAME, "invocation_count": INVOCATION_COUNT}


@app.post("/invocations/reset")
async def reset_invocations(response: Response):
    global INVOCATION_COUNT
    INVOCATION_COUNT = 0
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    return {"instance": INSTANCE_NAME, "invocation_count": INVOCATION_COUNT}


@app.patch("/products/{product_id}")
async def update_product(product_id: int, request: Request, response: Response):
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    payload = await request.json()
    for item in PRODUCTS:
        if item["id"] == product_id:
            item.update(payload)
            return {"instance": INSTANCE_NAME, "product": item}
    from fastapi import HTTPException
    raise HTTPException(status_code=404, detail="Product not found")


@app.get("/non-cacheable")
async def non_cacheable(response: Response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    return {"instance": INSTANCE_NAME, "cache": "disabled"}


@app.get("/products/{product_id}")
async def product(product_id: int, response: Response):
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    for item in PRODUCTS:
        if item["id"] == product_id:
            return {"instance": INSTANCE_NAME, "product": item}
    from fastapi import HTTPException

    raise HTTPException(status_code=404, detail="Product not found")


@app.get("/slow")
async def slow():
    await asyncio.sleep(float(os.getenv("SLOW_DELAY_SECONDS", "2")))
    return {"instance": INSTANCE_NAME, "status": "completed"}


@app.post("/echo")
async def echo(request: Request, response: Response):
    response.headers["X-Backend-Instance"] = INSTANCE_NAME
    content_type = request.headers.get("content-type", "")
    body = await request.body()
    if "application/json" in content_type:
        try:
            parsed = await request.json()
        except Exception:
            parsed = None
    else:
        parsed = None
    return {
        "instance": INSTANCE_NAME,
        "query": dict(request.query_params),
        "content_type": content_type,
        "body_text": body.decode("utf-8", errors="replace"),
        "json": parsed,
    }


@app.get("/error")
async def error():
    from fastapi import HTTPException

    raise HTTPException(status_code=500, detail="Simulated backend error")
