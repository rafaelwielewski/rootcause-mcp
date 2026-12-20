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

SKUS = ('SKU-HEADPHONES-01', 'SKU-KEYBOARD-02', 'SKU-MONITOR-03')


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


async def reset_all_services(
    client: httpx.AsyncClient,
    *,
    storefront_url: str,
    checkout_url: str,
    inventory_url: str,
) -> None:
    await asyncio.gather(
        client.post(f'{storefront_url}/internal/chaos', json={'scenario': 'normal', 'version': 'v1.2.0'}),
        client.post(f'{checkout_url}/internal/chaos', json={'scenario': 'normal', 'version': 'v1.4.1'}),
        client.post(f'{inventory_url}/internal/chaos', json={'scenario': 'normal', 'version': 'v1.1.3'}),
    )


async def apply_scenario(
    scenario: str,
    *,
    storefront_url: str = DEFAULT_STOREFRONT_URL,
    checkout_url: str = DEFAULT_CHECKOUT_URL,
    inventory_url: str = DEFAULT_INVENTORY_URL,
    grafana_url: str = DEFAULT_GRAFANA_URL,
) -> str:
    async with httpx.AsyncClient(timeout=5.0) as client:
        await reset_all_services(
            client,
            storefront_url=storefront_url,
            checkout_url=checkout_url,
            inventory_url=inventory_url,
        )

        if scenario == 'normal':
            return 'All services reset to healthy baseline (checkout-service v1.4.1).'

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
            return 'Activated scenario bad_deploy: checkout-service upgraded to v1.4.2 and failing with PaymentSigningKeyError.'

        raise ValueError(f"Unsupported scenario '{scenario}'. Available in Step 2: normal, bad_deploy.")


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
        while True:
            tick += 1
            try:
                if tick % 3 == 0:
                    await asyncio.gather(
                        client.get(f'{storefront_url}/health'),
                        client.get(f'{checkout_url}/health'),
                        client.get(f'{inventory_url}/health'),
                    )
                await client.get(f'{storefront_url}/catalog')
                await client.post(
                    f'{storefront_url}/orders',
                    json={
                        'sku': random.choice(SKUS),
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
    parser.add_argument('--scenario', choices=['normal', 'bad_deploy'], help='Activate a chaos scenario or reset to normal.')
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
