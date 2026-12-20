import argparse
import asyncio
import os
import random
import time

import httpx

DEFAULT_STOREFRONT_URL = os.environ.get('STOREFRONT_URL', 'http://localhost:8081').rstrip('/')
DEFAULT_CHECKOUT_URL = os.environ.get('CHECKOUT_URL', 'http://localhost:8082').rstrip('/')
DEFAULT_INVENTORY_URL = os.environ.get('INVENTORY_URL', 'http://localhost:8083').rstrip('/')
DEFAULT_GRAFANA_URL = os.environ.get('GRAFANA_URL', 'http://localhost:3000').rstrip('/')

NORMAL_SKUS = ('SKU-HEADPHONES-01', 'SKU-KEYBOARD-02', 'SKU-MONITOR-03')
POISON_SKU = 'SKU-LEGACY-BUNDLE-99'
ALL_SCENARIOS = (
    'normal',
    'bad_deploy',
    'downstream_timeout',
    'latency_regression',
    'poison_payload',
    'traffic_surge',
)


async def post_deployment_annotation(
    client: httpx.AsyncClient,
    *,
    grafana_url: str,
    service: str,
    version: str,
    commit: str,
    summary: str,
    when_ms: int | None = None,
) -> None:
    ts_ms = when_ms if when_ms is not None else int(time.time() * 1000)
    payload = {
        'time': ts_ms,
        'tags': [
            'deployment',
            f'service:{service}',
            f'version:{version}',
            f'commit:{commit}',
            'env:production',
            'actor:github-actions',
        ],
        'text': summary,
    }
    resp = await client.post(f'{grafana_url}/api/annotations', json=payload)
    resp.raise_for_status()


async def clear_recent_bad_deploy_annotations(client: httpx.AsyncClient, grafana_url: str) -> None:
    resp = await client.get(
        f'{grafana_url}/api/annotations',
        params={'tags': 'version:v1.4.2', 'limit': '50'},
    )
    if resp.status_code != 200:
        return
    for item in resp.json():
        ann_id = item.get('id')
        if ann_id is not None:
            await client.delete(f'{grafana_url}/api/annotations/{ann_id}')


async def reset_all_services(
    client: httpx.AsyncClient,
    *,
    storefront_url: str,
    checkout_url: str,
    inventory_url: str,
    grafana_url: str,
) -> None:
    await asyncio.gather(
        client.post(
            f'{storefront_url}/internal/chaos',
            json={'scenario': 'normal', 'version': 'v1.2.0', 'traffic_profile': 'normal'},
        ),
        client.post(f'{checkout_url}/internal/chaos', json={'scenario': 'normal', 'version': 'v1.4.1'}),
        client.post(f'{inventory_url}/internal/chaos', json={'scenario': 'normal', 'version': 'v1.1.3'}),
        clear_recent_bad_deploy_annotations(client, grafana_url),
    )


async def apply_scenario(
    scenario: str,
    *,
    storefront_url: str = DEFAULT_STOREFRONT_URL,
    checkout_url: str = DEFAULT_CHECKOUT_URL,
    inventory_url: str = DEFAULT_INVENTORY_URL,
    grafana_url: str = DEFAULT_GRAFANA_URL,
) -> str:
    if scenario not in ALL_SCENARIOS:
        raise ValueError(f"Unsupported scenario '{scenario}'. Available: {', '.join(ALL_SCENARIOS)}")

    async with httpx.AsyncClient(timeout=5.0) as client:
        await wait_until_ready(
            client,
            [
                f'{grafana_url}/api/health',
                f'{storefront_url}/health',
                f'{checkout_url}/health',
                f'{inventory_url}/health',
            ],
            timeout_seconds=45.0,
        )
        await reset_all_services(
            client,
            storefront_url=storefront_url,
            checkout_url=checkout_url,
            inventory_url=inventory_url,
            grafana_url=grafana_url,
        )

        if scenario == 'normal':
            return 'All services reset to healthy baseline.'

        if scenario == 'bad_deploy':
            await client.post(
                f'{checkout_url}/internal/chaos',
                json={'scenario': 'bad_deploy', 'version': 'v1.4.2'},
            )
            await post_deployment_annotation(
                client,
                grafana_url=grafana_url,
                service='checkout-service',
                version='v1.4.2',
                commit='8c4d2a1',
                summary='Deployed checkout-service v1.4.2 (commit 8c4d2a1): switched payment gateway client to payment_signer_v2',
            )
            return 'Activated bad_deploy: checkout-service v1.4.2 failing with PaymentSigningKeyError.'

        if scenario == 'downstream_timeout':
            await client.post(
                f'{checkout_url}/internal/chaos',
                json={'scenario': 'downstream_timeout', 'version': 'v1.4.1'},
            )
            return 'Activated downstream_timeout: external acquirer gateway timing out (2600ms > 2000ms storefront timeout).'

        if scenario == 'latency_regression':
            await client.post(
                f'{inventory_service_url(inventory_url)}/internal/chaos',
                json={'scenario': 'latency_regression', 'version': 'v1.1.3'},
            )
            return 'Activated latency_regression: unindexed sequential scan on inventory-service (~1100ms p95, 0% 5xx).'

        if scenario == 'poison_payload':
            await asyncio.gather(
                client.post(
                    f'{inventory_url}/internal/chaos',
                    json={'scenario': 'poison_payload', 'version': 'v1.1.3'},
                ),
                client.post(
                    f'{storefront_url}/internal/chaos',
                    json={'scenario': 'normal', 'version': 'v1.2.0', 'traffic_profile': 'poison_payload'},
                ),
            )
            return 'Activated poison_payload: intermittent ZeroDivisionError for SKU-LEGACY-BUNDLE-99 amidst heavy probe noise.'

        if scenario == 'traffic_surge':
            await client.post(
                f'{storefront_url}/internal/chaos',
                json={'scenario': 'traffic_surge', 'version': 'v1.2.0', 'traffic_profile': 'traffic_surge'},
            )
            return 'Activated traffic_surge: flash-sale bot burst triggering HTTP 429 rate limiting on storefront-api.'

        return f'Activated {scenario}.'


def inventory_service_url(url: str) -> str:
    return url.rstrip('/')


async def wait_until_ready(
    client: httpx.AsyncClient,
    urls: list[str],
    timeout_seconds: float = 90.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        all_up = True
        for url in urls:
            try:
                resp = await client.get(url)
                if resp.status_code >= 500:
                    all_up = False
                    break
            except Exception:
                all_up = False
                break
        if all_up:
            return
        await asyncio.sleep(1.5)
    raise RuntimeError(f'Timed out waiting for demo dependencies: {urls}')


async def seed_baseline_deployments_if_empty(client: httpx.AsyncClient, grafana_url: str) -> None:
    resp = await client.get(f'{grafana_url}/api/annotations', params={'tags': 'deployment', 'limit': '5'})
    if resp.status_code == 200 and resp.json():
        return
    base_ms = int((time.time() - 3600) * 1000)
    await post_deployment_annotation(
        client,
        grafana_url=grafana_url,
        service='inventory-service',
        version='v1.1.3',
        commit='3a19b0e',
        summary='Deployed inventory-service v1.1.3 (commit 3a19b0e): stock reservation query cleanup',
        when_ms=base_ms - 1800000,
    )
    await post_deployment_annotation(
        client,
        grafana_url=grafana_url,
        service='storefront-api',
        version='v1.2.0',
        commit='5f92c11',
        summary='Deployed storefront-api v1.2.0 (commit 5f92c11): catalog caching headers',
        when_ms=base_ms - 900000,
    )
    await post_deployment_annotation(
        client,
        grafana_url=grafana_url,
        service='checkout-service',
        version='v1.4.1',
        commit='1d70e44',
        summary='Deployed checkout-service v1.4.1 (commit 1d70e44): stable payment gateway client v1',
        when_ms=base_ms,
    )


async def run_traffic_loop(
    *,
    storefront_url: str,
    checkout_url: str,
    inventory_url: str,
    grafana_url: str,
) -> None:
    async with httpx.AsyncClient(timeout=5.0) as client:
        await wait_until_ready(
            client,
            [
                f'{grafana_url}/api/health',
                f'{storefront_url}/health',
                f'{checkout_url}/health',
                f'{inventory_url}/health',
            ],
        )
        await seed_baseline_deployments_if_empty(client, grafana_url)

        tick = 0
        traffic_profile = 'normal'
        while True:
            tick += 1
            try:
                if tick % 4 == 1:
                    chaos_state = (await client.get(f'{storefront_url}/internal/chaos')).json()
                    traffic_profile = str(chaos_state.get('traffic_profile', 'normal'))

                if traffic_profile == 'traffic_surge':
                    burst_headers = {'X-Client-Source': 'promo-bot-burst'}
                    burst_calls = [client.get(f'{storefront_url}/catalog', headers=burst_headers) for _ in range(12)] + [
                        client.post(
                            f'{storefront_url}/orders',
                            json={'sku': random.choice(NORMAL_SKUS), 'quantity': 1, 'amount_cents': 9900},
                            headers=burst_headers,
                        )
                        for _ in range(6)
                    ]
                    await asyncio.gather(*burst_calls, return_exceptions=True)
                    await asyncio.sleep(0.35)
                    continue

                if traffic_profile == 'poison_payload':
                    noise_calls = [
                        client.get(f'{inventory_url}/health'),
                        client.get(f'{inventory_url}/readyz'),
                        client.get(f'{storefront_url}/health'),
                        client.get(f'{checkout_url}/health'),
                    ]
                    await asyncio.gather(*noise_calls, return_exceptions=True)
                    use_poison = (tick % 4) == 0
                    chosen_sku = POISON_SKU if use_poison else random.choice(NORMAL_SKUS)
                    chosen_method = 'voucher' if use_poison else 'card'
                    await client.post(
                        f'{storefront_url}/orders',
                        json={
                            'sku': chosen_sku,
                            'quantity': 2,
                            'amount_cents': 14900,
                            'payment_method': chosen_method,
                        },
                    )
                    await asyncio.sleep(0.35)
                    continue

                if tick % 3 == 0:
                    await asyncio.gather(
                        client.get(f'{storefront_url}/health'),
                        client.get(f'{checkout_url}/health'),
                        client.get(f'{inventory_url}/health'),
                        return_exceptions=True,
                    )
                await client.get(f'{storefront_url}/catalog')
                await client.post(
                    f'{storefront_url}/orders',
                    json={
                        'sku': random.choice(NORMAL_SKUS),
                        'quantity': random.randint(1, 3),
                        'amount_cents': random.choice((4900, 12900, 19900, 34900)),
                        'payment_method': 'card',
                    },
                )
            except Exception:
                pass
            await asyncio.sleep(0.5)


async def print_status(storefront_url: str, checkout_url: str, inventory_url: str) -> None:
    async with httpx.AsyncClient(timeout=3.0) as client:
        for name, url in (
            ('storefront-api', storefront_url),
            ('checkout-service', checkout_url),
            ('inventory-service', inventory_url),
        ):
            resp = await client.get(f'{url}/internal/chaos')
            print(f'{name}: {resp.json()}')


def main() -> None:
    parser = argparse.ArgumentParser(description='Traffic generator and chaos scenario controller for rootcause-mcp demo.')
    parser.add_argument('--loop', action='store_true', help='Run continuous background traffic loop.')
    parser.add_argument('--scenario', choices=ALL_SCENARIOS, help='Activate one of the 5 chaos scenarios or reset to normal.')
    parser.add_argument('--status', action='store_true', help='Show current chaos state across demo services.')
    args = parser.parse_args()

    if args.loop:
        asyncio.run(
            run_traffic_loop(
                storefront_url=DEFAULT_STOREFRONT_URL,
                checkout_url=DEFAULT_CHECKOUT_URL,
                inventory_url=DEFAULT_INVENTORY_URL,
                grafana_url=DEFAULT_GRAFANA_URL,
            ),
        )
        return

    if args.status:
        asyncio.run(print_status(DEFAULT_STOREFRONT_URL, DEFAULT_CHECKOUT_URL, DEFAULT_INVENTORY_URL))
        return

    target = args.scenario or 'normal'
    msg = asyncio.run(apply_scenario(target))
    print(msg)


if __name__ == '__main__':
    main()
