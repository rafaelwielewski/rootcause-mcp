import asyncio
import random

from common_otel import current_trace_id_hex, setup_service_telemetry
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from pydantic import BaseModel

app = FastAPI(title='checkout-service')
# checkout-service logs in plain unstructured text with [trace_id=...] in the message body.
tracer, logger = setup_service_telemetry(
    app,
    service_name='checkout-service',
    service_version='v1.4.1',
    structured_json_logs=False,
)

STATE: dict[str, str] = {
    'scenario': 'normal',
    'version': 'v1.4.1',
}


class ChaosUpdate(BaseModel):
    scenario: str
    version: str | None = None


class CheckoutPayload(BaseModel):
    order_id: str
    sku: str
    amount_cents: int
    payment_method: str = 'card'


class PaymentSigningKeyError(RuntimeError):
    pass


class PaymentGatewayTimeoutError(TimeoutError):
    pass


@app.get('/health')
async def health() -> dict[str, str]:
    await logger.emit('INFO', 'GET /health status=ready', trace_id=current_trace_id_hex())
    return {'status': 'ok', 'service': 'checkout-service', 'version': STATE['version']}


@app.get('/internal/chaos')
async def get_chaos() -> dict[str, str]:
    return dict(STATE)


@app.post('/internal/chaos')
async def set_chaos(body: ChaosUpdate) -> dict[str, str]:
    STATE['scenario'] = body.scenario
    if body.version:
        STATE['version'] = body.version
    elif body.scenario != 'bad_deploy':
        STATE['version'] = 'v1.4.1'
    return dict(STATE)


@app.post('/checkout')
async def process_checkout(payload: CheckoutPayload) -> JSONResponse:
    trace_id = current_trace_id_hex()
    current_version = STATE['version']
    scenario = STATE['scenario']

    if scenario == 'bad_deploy':
        err_msg = (
            f'PaymentSigningKeyError: Missing required env var PAYMENT_SIGNING_KEY_V2 '
            f'for payment_signer_v2 in {current_version} (order_id={payload.order_id})'
        )
        with tracer.start_as_current_span('payment.sign_request_v2') as child_span:
            child_span.set_attribute('service.version', current_version)
            exc = PaymentSigningKeyError(err_msg)
            child_span.record_exception(exc)
            child_span.set_status(Status(StatusCode.ERROR, err_msg))

        server_span = trace.get_current_span()
        server_span.set_attribute('service.version', current_version)
        server_span.set_status(Status(StatusCode.ERROR, err_msg))

        await logger.emit('ERROR', err_msg, trace_id=trace_id)
        return JSONResponse(
            status_code=500,
            content={'error': 'payment_signing_failed', 'detail': err_msg, 'version': current_version},
        )

    if scenario == 'downstream_timeout':
        timeout_ms = 2600
        err_msg = (
            f'PaymentGatewayTimeoutError: External payment gateway api.acquirer-payments.example '
            f'timed out after {timeout_ms}ms during POST /v1/authorizations (order_id={payload.order_id})'
        )
        with tracer.start_as_current_span(
            'http.client POST acquirer-payments/v1/authorizations',
            kind=SpanKind.CLIENT,
        ) as gw_span:
            gw_span.set_attribute('peer.service', 'acquirer-payments-gateway')
            gw_span.set_attribute('server.address', 'api.acquirer-payments.example')
            gw_span.set_attribute('http.request.method', 'POST')
            await asyncio.sleep(timeout_ms / 1000.0)
            exc = PaymentGatewayTimeoutError(err_msg)
            gw_span.record_exception(exc)
            gw_span.set_status(Status(StatusCode.ERROR, err_msg))

        server_span = trace.get_current_span()
        server_span.set_status(Status(StatusCode.ERROR, err_msg))
        await logger.emit('ERROR', err_msg, trace_id=trace_id)
        return JSONResponse(
            status_code=504,
            content={'error': 'acquirer_gateway_timeout', 'detail': err_msg},
        )

    with tracer.start_as_current_span('payment.authorize_gateway', kind=SpanKind.CLIENT) as child_span:
        child_span.set_attribute('peer.service', 'acquirer-payments-gateway')
        child_span.set_attribute('payment.method', payload.payment_method)
        child_span.set_attribute('service.version', current_version)
        await asyncio.sleep(random.uniform(0.025, 0.065))

    await logger.emit(
        'INFO',
        f'Authorized payment for order_id={payload.order_id} amount_cents={payload.amount_cents} version={current_version}',
        trace_id=trace_id,
    )
    return JSONResponse(
        status_code=200,
        content={'status': 'authorized', 'order_id': payload.order_id, 'version': current_version},
    )
