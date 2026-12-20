import os
import time
import uuid
from collections import deque

import httpx
from common_otel import current_trace_id_hex, inject_trace_headers, setup_service_telemetry
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import BaseModel

INVENTORY_URL = os.environ.get('INVENTORY_URL', 'http://inventory-service:8083').rstrip('/')
CHECKOUT_URL = os.environ.get('CHECKOUT_URL', 'http://checkout-service:8082').rstrip('/')
RATE_LIMIT_RPS = 8

app = FastAPI(title='storefront-api')
tracer, logger = setup_service_telemetry(
    app,
    service_name='storefront-api',
    service_version='v1.2.0',
    structured_json_logs=True,
)
http_client = httpx.AsyncClient(timeout=2.0)

STATE: dict[str, str] = {
    'scenario': 'normal',
    'version': 'v1.2.0',
    'traffic_profile': 'normal',
}
REQUEST_TIMESTAMPS: deque[float] = deque()


class ChaosUpdate(BaseModel):
    scenario: str
    version: str | None = None
    traffic_profile: str | None = None


class CreateOrderRequest(BaseModel):
    sku: str = 'SKU-HEADPHONES-01'
    quantity: int = 1
    amount_cents: int = 19900
    payment_method: str = 'card'


def _is_rate_limited() -> bool:
    now = time.monotonic()
    while REQUEST_TIMESTAMPS and (now - REQUEST_TIMESTAMPS[0]) > 1.0:
        REQUEST_TIMESTAMPS.popleft()
    if len(REQUEST_TIMESTAMPS) >= RATE_LIMIT_RPS:
        return True
    REQUEST_TIMESTAMPS.append(now)
    return False


@app.get('/health')
async def health() -> dict[str, str]:
    await logger.emit('INFO', 'GET /health ok', trace_id=current_trace_id_hex())
    return {'status': 'ok', 'service': 'storefront-api'}


@app.get('/internal/chaos')
async def get_chaos() -> dict[str, str]:
    return dict(STATE)


@app.post('/internal/chaos')
async def set_chaos(body: ChaosUpdate) -> dict[str, str]:
    STATE['scenario'] = body.scenario
    if body.version:
        STATE['version'] = body.version
    if body.traffic_profile:
        STATE['traffic_profile'] = body.traffic_profile
    elif body.scenario == 'normal':
        STATE['traffic_profile'] = 'normal'
    REQUEST_TIMESTAMPS.clear()
    return dict(STATE)


@app.get('/catalog')
async def get_catalog(request: Request) -> JSONResponse:
    if STATE['scenario'] == 'traffic_surge' and _is_rate_limited():
        client_src = request.headers.get('x-client-source', 'unknown')
        await logger.emit(
            'WARNING',
            f'RateLimitExceeded: HTTP 429 on GET /catalog (limit={RATE_LIMIT_RPS}req/s, client_source={client_src})',
            trace_id=current_trace_id_hex(),
            extra={'client_source': client_src, 'http_status': 429},
        )
        return JSONResponse(status_code=429, content={'error': 'rate_limit_exceeded', 'retry_after_seconds': 1})

    with tracer.start_as_current_span('http.client GET inventory-service/stock', kind=SpanKind.CLIENT):
        resp = await http_client.get(f'{INVENTORY_URL}/stock', headers=inject_trace_headers())
    return JSONResponse(status_code=resp.status_code, content=resp.json())


@app.post('/orders')
async def create_order(body: CreateOrderRequest, request: Request) -> JSONResponse:
    trace_id = current_trace_id_hex()
    if STATE['scenario'] == 'traffic_surge' and _is_rate_limited():
        client_src = request.headers.get('x-client-source', 'unknown')
        await logger.emit(
            'WARNING',
            f'RateLimitExceeded: HTTP 429 on POST /orders (limit={RATE_LIMIT_RPS}req/s, client_source={client_src})',
            trace_id=trace_id,
            extra={'client_source': client_src, 'http_status': 429},
        )
        return JSONResponse(status_code=429, content={'error': 'rate_limit_exceeded', 'retry_after_seconds': 1})

    order_id = f'ord-{uuid.uuid4().hex[:8]}'

    with tracer.start_as_current_span('http.client POST inventory-service/reserve', kind=SpanKind.CLIENT) as inv_span:
        inv_resp = await http_client.post(
            f'{INVENTORY_URL}/reserve',
            json={'sku': body.sku, 'quantity': body.quantity, 'payment_method': body.payment_method},
            headers=inject_trace_headers(),
        )
        inv_span.set_attribute('http.response.status_code', inv_resp.status_code)
        if inv_resp.status_code >= 500:
            inv_span.set_status(Status(StatusCode.ERROR, f'inventory HTTP {inv_resp.status_code}'))

    if inv_resp.status_code >= 400:
        await logger.emit(
            'ERROR',
            f'Order {order_id} failed during stock reservation for sku={body.sku} (inventory-service HTTP {inv_resp.status_code})',
            trace_id=trace_id,
            extra={'sku': body.sku},
        )
        return JSONResponse(status_code=502, content={'error': 'inventory_failed', 'order_id': order_id, 'sku': body.sku})

    try:
        with tracer.start_as_current_span('http.client POST checkout-service/checkout', kind=SpanKind.CLIENT) as chk_span:
            chk_resp = await http_client.post(
                f'{CHECKOUT_URL}/checkout',
                json={
                    'order_id': order_id,
                    'sku': body.sku,
                    'amount_cents': body.amount_cents,
                    'payment_method': body.payment_method,
                },
                headers=inject_trace_headers(),
            )
            chk_span.set_attribute('http.response.status_code', chk_resp.status_code)
            if chk_resp.status_code >= 500:
                chk_span.set_status(Status(StatusCode.ERROR, f'checkout HTTP {chk_resp.status_code}'))
    except httpx.TimeoutException:
        err_detail = f'Order {order_id} timed out after 2000ms waiting for checkout-service POST /checkout'
        trace.get_current_span().set_status(Status(StatusCode.ERROR, err_detail))
        await logger.emit('ERROR', err_detail, trace_id=trace_id)
        return JSONResponse(status_code=504, content={'error': 'checkout_timeout', 'order_id': order_id})

    if chk_resp.status_code >= 500:
        await logger.emit(
            'ERROR',
            f'Order {order_id} failed because checkout-service returned HTTP {chk_resp.status_code}',
            trace_id=trace_id,
        )
        return JSONResponse(
            status_code=502,
            content={'error': 'checkout_upstream_error', 'order_id': order_id, 'upstream_status': chk_resp.status_code},
        )

    await logger.emit('INFO', f'Order {order_id} completed for sku={body.sku}', trace_id=trace_id)
    return JSONResponse(status_code=201, content={'order_id': order_id, 'status': 'completed'})
