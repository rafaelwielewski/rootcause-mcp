import os
import uuid

import httpx
from common_otel import current_trace_id_hex, inject_trace_headers, setup_service_telemetry
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import BaseModel

INVENTORY_URL = os.environ.get('INVENTORY_URL', 'http://inventory-service:8083').rstrip('/')
CHECKOUT_URL = os.environ.get('CHECKOUT_URL', 'http://checkout-service:8082').rstrip('/')

app = FastAPI(title='storefront-api')
tracer, logger = setup_service_telemetry(
    app,
    service_name='storefront-api',
    service_version='v1.2.0',
    structured_json_logs=True,
)
http_client = httpx.AsyncClient(timeout=3.0)

STATE: dict[str, str] = {
    'scenario': 'normal',
    'version': 'v1.2.0',
}


class ChaosUpdate(BaseModel):
    scenario: str
    version: str | None = None


class CreateOrderRequest(BaseModel):
    sku: str = 'SKU-HEADPHONES-01'
    quantity: int = 1
    amount_cents: int = 19900
    payment_method: str = 'card'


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
    return dict(STATE)


@app.get('/catalog')
async def get_catalog() -> JSONResponse:
    with tracer.start_as_current_span('http.client GET inventory-service/stock', kind=SpanKind.CLIENT):
        resp = await http_client.get(f'{INVENTORY_URL}/stock', headers=inject_trace_headers())
    return JSONResponse(status_code=resp.status_code, content=resp.json())


@app.post('/orders')
async def create_order(body: CreateOrderRequest) -> JSONResponse:
    order_id = f'ord-{uuid.uuid4().hex[:8]}'
    trace_id = current_trace_id_hex()

    with tracer.start_as_current_span('http.client POST inventory-service/reserve', kind=SpanKind.CLIENT) as inv_span:
        inv_resp = await http_client.post(
            f'{INVENTORY_URL}/reserve',
            json={'sku': body.sku, 'quantity': body.quantity},
            headers=inject_trace_headers(),
        )
        inv_span.set_attribute('http.response.status_code', inv_resp.status_code)
        if inv_resp.status_code >= 500:
            inv_span.set_status(Status(StatusCode.ERROR, f'inventory HTTP {inv_resp.status_code}'))

    if inv_resp.status_code >= 400:
        await logger.emit(
            'ERROR',
            f'Order {order_id} failed during stock reservation (HTTP {inv_resp.status_code})',
            trace_id=trace_id,
        )
        return JSONResponse(status_code=502, content={'error': 'inventory_failed', 'order_id': order_id})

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
    except httpx.TimeoutException as exc:
        trace.get_current_span().set_status(Status(StatusCode.ERROR, 'checkout-service timeout'))
        await logger.emit(
            'ERROR',
            f'Order {order_id} timed out waiting for checkout-service: {exc}',
            trace_id=trace_id,
        )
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

    await logger.emit('INFO', f'Order {order_id} completed', trace_id=trace_id)
    return JSONResponse(status_code=201, content={'order_id': order_id, 'status': 'completed'})
