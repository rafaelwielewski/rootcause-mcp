import asyncio
import random

from common_otel import current_trace_id_hex, setup_service_telemetry
from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title='inventory-service')
tracer, logger = setup_service_telemetry(
    app,
    service_name='inventory-service',
    service_version='v1.1.3',
    structured_json_logs=True,
)

STATE: dict[str, str] = {
    'scenario': 'normal',
    'version': 'v1.1.3',
}


class ChaosUpdate(BaseModel):
    scenario: str
    version: str | None = None


class ReservePayload(BaseModel):
    sku: str
    quantity: int = 1


@app.get('/health')
async def health() -> dict[str, str]:
    await logger.emit('INFO', 'GET /health probe ok', trace_id=current_trace_id_hex())
    return {'status': 'ok', 'service': 'inventory-service'}


@app.get('/internal/chaos')
async def get_chaos() -> dict[str, str]:
    return dict(STATE)


@app.post('/internal/chaos')
async def set_chaos(body: ChaosUpdate) -> dict[str, str]:
    STATE['scenario'] = body.scenario
    if body.version:
        STATE['version'] = body.version
    return dict(STATE)


@app.get('/stock')
async def list_stock() -> dict[str, object]:
    with tracer.start_as_current_span('db.query_catalog_stock'):
        await asyncio.sleep(random.uniform(0.008, 0.022))
    return {
        'items': [
            {'sku': 'SKU-HEADPHONES-01', 'available': 42},
            {'sku': 'SKU-KEYBOARD-02', 'available': 19},
            {'sku': 'SKU-MONITOR-03', 'available': 8},
        ],
    }


@app.post('/reserve')
async def reserve_stock(payload: ReservePayload) -> dict[str, object]:
    with tracer.start_as_current_span('db.reserve_inventory_row') as span:
        span.set_attribute('inventory.sku', payload.sku)
        span.set_attribute('inventory.quantity', payload.quantity)
        await asyncio.sleep(random.uniform(0.012, 0.030))
    await logger.emit(
        'INFO',
        f'Reserved {payload.quantity} unit(s) for sku={payload.sku}',
        trace_id=current_trace_id_hex(),
        extra={'sku': payload.sku},
    )
    return {'reserved': True, 'sku': payload.sku, 'quantity': payload.quantity}
