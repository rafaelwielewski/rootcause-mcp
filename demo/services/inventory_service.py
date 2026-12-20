import asyncio
import random
import traceback

from common_otel import current_trace_id_hex, setup_service_telemetry
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode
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

LEGACY_POISON_SKU = 'SKU-LEGACY-BUNDLE-99'


class ChaosUpdate(BaseModel):
    scenario: str
    version: str | None = None


class ReservePayload(BaseModel):
    sku: str
    quantity: int = 1
    payment_method: str = 'card'


def _compute_legacy_shipping_ratio(sku: str, quantity: int, unit_weight_grams: int) -> float:
    return (quantity * 1000.0) / unit_weight_grams


@app.get('/health')
async def health() -> dict[str, str]:
    await logger.emit('INFO', 'GET /health probe ok', trace_id=current_trace_id_hex())
    return {'status': 'ok', 'service': 'inventory-service'}


@app.get('/readyz')
async def readyz() -> dict[str, str]:
    await logger.emit('INFO', 'GET /readyz readiness check passed', trace_id=current_trace_id_hex())
    return {'status': 'ready', 'service': 'inventory-service'}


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
    scenario = STATE['scenario']
    if scenario == 'latency_regression':
        with tracer.start_as_current_span('db.scan_warehouse_ledger_unindexed') as span:
            delay_s = random.uniform(0.65, 0.90)
            span.set_attribute('db.system', 'postgresql')
            span.set_attribute(
                'db.statement',
                'SELECT sku, SUM(delta) FROM warehouse_stock_ledger GROUP BY sku',
            )
            span.set_attribute('db.rows_examined', 148000)
            await asyncio.sleep(delay_s)
    else:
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
async def reserve_stock(payload: ReservePayload) -> JSONResponse:
    trace_id = current_trace_id_hex()
    scenario = STATE['scenario']

    if scenario == 'latency_regression':
        with tracer.start_as_current_span('db.scan_warehouse_ledger_unindexed') as span:
            delay_s = random.uniform(0.95, 1.30)
            span.set_attribute('db.system', 'postgresql')
            span.set_attribute(
                'db.statement',
                'SELECT * FROM warehouse_stock_ledger WHERE sku = $1 ORDER BY created_at DESC',
            )
            span.set_attribute('db.rows_examined', 184200)
            span.set_attribute('inventory.sku', payload.sku)
            await asyncio.sleep(delay_s)

        await logger.emit(
            'WARNING',
            (
                f'Slow query in reserve_stock ({int(delay_s * 1000)}ms): sequential scan on '
                f'warehouse_stock_ledger examined 184200 rows for sku={payload.sku} '
                '(missing composite index idx_warehouse_ledger_sku_created_at)'
            ),
            trace_id=trace_id,
            extra={'sku': payload.sku, 'rows_examined': 184200},
        )
        return JSONResponse(
            status_code=200,
            content={'reserved': True, 'sku': payload.sku, 'quantity': payload.quantity},
        )

    if scenario == 'poison_payload' and payload.sku == LEGACY_POISON_SKU:
        with tracer.start_as_current_span('inventory.calculate_shipping_allocation') as span:
            span.set_attribute('inventory.sku', payload.sku)
            span.set_attribute('inventory.unit_weight_grams', 0)
            try:
                _compute_legacy_shipping_ratio(payload.sku, payload.quantity, unit_weight_grams=0)
            except ZeroDivisionError as exc:
                tb_str = traceback.format_exc()
                err_headline = (
                    f'ZeroDivisionError: unit_weight_grams is 0 for legacy bundle '
                    f'sku={payload.sku} with payment_method={payload.payment_method}'
                )
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, err_headline))
                trace.get_current_span().set_status(Status(StatusCode.ERROR, err_headline))
                await logger.emit(
                    'ERROR',
                    f'{err_headline}\n{tb_str}',
                    trace_id=trace_id,
                    extra={'sku': payload.sku, 'payment_method': payload.payment_method},
                )
                return JSONResponse(
                    status_code=500,
                    content={'error': 'invalid_sku_weight', 'sku': payload.sku},
                )

    with tracer.start_as_current_span('db.reserve_inventory_row') as span:
        span.set_attribute('inventory.sku', payload.sku)
        span.set_attribute('inventory.quantity', payload.quantity)
        await asyncio.sleep(random.uniform(0.012, 0.028))

    await logger.emit(
        'INFO',
        f'Reserved {payload.quantity} unit(s) for sku={payload.sku}',
        trace_id=trace_id,
        extra={'sku': payload.sku},
    )
    return JSONResponse(
        status_code=200,
        content={'reserved': True, 'sku': payload.sku, 'quantity': payload.quantity},
    )
