# rootcause-mcp

> **OpenTelemetry standardized how we emit telemetry. `rootcause-mcp` standardizes how AI agents query it.**

Designed by me, implemented with AI coding agents (Antigravity and Claude Code), and validated with an automated test suite and a live evaluation benchmark.

[![CI](https://github.com/rafaelwielewski/rootcause-mcp/actions/workflows/ci.yaml/badge.svg)](https://github.com/rafaelwielewski/rootcause-mcp/actions/workflows/ci.yaml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-2.x%20Read--Only-6B46C1)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/license-MIT-2EA44F)](LICENSE)
[![Coverage](https://img.shields.io/badge/coverage-%E2%89%A590%25-2EA44F)](#development)

**`rootcause-mcp`** is a strictly **read-only** Model Context Protocol (MCP) server in Python for production incident investigation. It fans out across one or more observability backends in parallel, normalizes logs, error groups, metrics, distributed traces, and deployments into a unified schema, strips operational noise, enforces strict response budgets, and degrades gracefully when a backend lacks a signal or times out.

<p align="center">
  <img src="https://raw.githubusercontent.com/rafaelwielewski/rootcause-mcp/main/docs/assets/demo.gif" alt="rootcause-mcp live incident triage demo" width="900" />
</p>

---

## Why `rootcause-mcp`?

Real production environments rarely have a single clean JSON telemetry pipe:

- **Fragmented backends:** logs in one place, error tracking in another, metrics/traces in a third, deployments in CI/CD.
- **Unstructured plain-text logs:** real services often emit free-text log lines with a trace ID embedded in the message (`[trace_id=...]`) rather than clean JSON.
- **Noisy streams:** health checks (`GET /health`, `GET /readyz`, `GET /metrics`) and repetitive errors quickly exhaust LLM context windows.
- **Partial availability:** a single unreachable backend should not block an incident triage.
- **Production safety:** on-call investigation tools must be strictly **read-only** (`readOnlyHint=True`, `destructiveHint=False`) with credentials loaded only from environment variables or standard provider auth.

`rootcause-mcp` solves these in one pluggable MCP server:

- **7 read-only MCP tools** + **2 MCP resources** + **3 incident workflow prompts**
- **Parallel fan-out with partial-failure resilience** (`FanOutService`) — per-backend timeouts, capability gating, and structured `warnings` instead of crashing the whole call
- **Plain-text aware noise filtering & template grouping** (`NoiseFilterService` + `LogTemplateService`) — drops probe noise, redacts secrets (`Authorization`, `api_key`), and collapses dynamic IDs/numbers into stable error signatures
- **Token-safe response budgets** (`ResponseBudgetService`) — caps items, trims stack traces (keeping head + tail frames), downsamples dense metric series, and prioritizes root + error spans in traces
- **Zero-core-change adapter plugins** via Python `entry_points` (`rootcause_mcp.adapters`)

---

## Architecture

```mermaid
flowchart LR
    Client["MCP Client<br/>(Claude Code / Antigravity / Custom Agent)"]

    subgraph Server["rootcause-mcp (Read-Only MCP Server)"]
        direction TB
        Surface["MCP Surface<br/>7 Tools · 2 Resources · 3 Prompts"]
        Usecases["Async Investigation Usecases<br/>investigate_window · inspect_trace · search_logs · ..."]
        Services["Core Domain Services<br/>FanOutService · NoiseFilterService · ResponseBudgetService"]
        Registry["Adapter Registry<br/>built-ins + entry_points(rootcause_mcp.adapters)"]

        Surface --> Usecases --> Services --> Registry
    end

    subgraph Backends["Observability & Deployment Backends (Read-Only)"]
        LGTM["Grafana LGTM Adapter (Ready)<br/>Loki · Tempo · Prometheus · Grafana Annotations"]
        GCP["GCP Cloud Logging Adapter (Ready)<br/>Cloud Logging REST v2 (ADC / gcloud_account)"]
        Sentry["Sentry Adapter (Ready)<br/>Issues · Latest Events · Releases"]
        AWS["AWS CloudWatch Adapter (Ready)<br/>Logs · API GW Access Logs · Metrics · Alarms"]
        GH["GitHub Deployments Adapter (Ready)<br/>Actions Runs · Releases · Deployments API"]
        Plugins["Custom Plugins via entry_points<br/>GitLab · Octopus · ArgoCD · Datadog · Elastic · ..."]
    end

    Client <-->|"MCP stdio / Streamable HTTP + OAuth 2.0"| Surface
    Registry -->|"httpx.AsyncClient + asyncio.gather"| LGTM
    Registry -->|"httpx.AsyncClient + logging.read"| GCP
    Registry -->|"httpx.AsyncClient + Bearer"| Sentry
    Registry -->|"boto3 (to_thread, read-only)"| AWS
    Registry -->|"httpx.AsyncClient + Bearer"| GH
    Registry -.->|"Plugin contract"| Plugins
```

---

## Example Investigation

With the local demo running the `bad_deploy` scenario, asking an MCP-connected assistant:

> **User:** *"Why are customer orders failing right now, and did anything change after the last deploy?"*

The agent calls `list_services`, `investigate_window`, `inspect_trace`, and `list_deployments`, then returns:

> **Agent:** Customer orders (`POST /orders`) are failing because **`checkout-service` `v1.4.2`** throws `PaymentSigningKeyError` due to a missing `PAYMENT_SIGNING_KEY_V2` environment variable, returning HTTP `500` to `storefront-api` (which surfaces HTTP `502` to customers). `inventory-service` is healthy.
>
> | Service | Status | 5xx Ratio | p95 Latency | Top Error Signature |
> | :--- | :--- | :--- | :--- | :--- |
> | `checkout-service` | **CRITICAL** | ~75.4% | 4.8 ms (fast-fail) | `PaymentSigningKeyError: Missing required env var PAYMENT_SIGNING_KEY_V2 for payment_signer_v2 in v1.4.2 (order_id=<ID>)` |
> | `storefront-api` | **CRITICAL** | ~43.0% | 47.3 ms | `Order ord-<ID> failed because checkout-service returned HTTP 500` |
> | `inventory-service` | **HEALTHY** | 0.0% | 44.8 ms | *(0 errors)* |
>
> - **Correlated Trace ID:** `61460d8712c2a30db2c8756755e6074c` (links the `storefront-api` 502 span directly to the failing `payment.sign_request_v2` span and plain-text error log in `checkout-service`).
> - **Deployment Correlation:** `checkout-service` `v1.4.2` (`commit 8c4d2a1`, actor `github-actions`, summary: *"switched payment gateway client to payment_signer_v2"*) was deployed right before errors spiked and p95 latency dropped from ~45 ms to ~4.8 ms (fast-fail before gateway call). Previous healthy release: `v1.4.1` (`commit 1d70e44`).
> - **Recommended Remediation:**
>   1. **Rollback** `checkout-service` to `v1.4.1` (`commit 1d70e44`) for immediate recovery.
>   2. **Roll-forward:** inject `PAYMENT_SIGNING_KEY_V2` in production runtime config and redeploy `v1.4.2`.

---

## Quickstart

### 1. Run the Local OpenTelemetry Demo (Docker Compose)

The repository includes a self-contained demo stack (`grafana/otel-lgtm` + 3 instrumented FastAPI microservices + traffic generator + 5 failure scenarios). `checkout-service` intentionally emits **unstructured plain-text logs** with `[trace_id=...]` to mirror real-world services.

```bash
git clone https://github.com/rafaelwielewski/rootcause-mcp.git
cd rootcause-mcp
make setup

# Start Grafana LGTM + storefront-api + checkout-service + inventory-service + traffic generator
make demo-up

# Verify connectivity to all configured backends
uv run rootcause-mcp doctor --config demo/config.demo.yaml

# Trigger an incident scenario
make chaos ARGS='--scenario bad_deploy'
```

Available chaos scenarios: `normal`, `bad_deploy`, `downstream_timeout`, `latency_regression`, `poison_payload`, `traffic_surge`.

Tear down the demo stack when finished:

```bash
make demo-down
```

### 2. Connect to Your MCP Client

#### Claude Code (workspace `.mcp.json` or global install)

The repo ships with a ready-to-use `.mcp.json` for the local demo. To register it across all workspaces straight from GitHub (no clone needed):

```bash
claude mcp add --scope user \
  -e ROOTCAUSE_CONFIG=/path/to/your/rootcause.yaml \
  rootcause -- uvx --from git+https://github.com/rafaelwielewski/rootcause-mcp rootcause-mcp
```

Optional backends ship as extras, e.g. `uvx --from 'rootcause-mcp[gcp,aws] @ git+https://github.com/rafaelwielewski/rootcause-mcp' rootcause-mcp`.

From a local checkout instead:

```bash
uv tool install --editable /path/to/rootcause-mcp
claude mcp add --scope user \
  -e ROOTCAUSE_CONFIG=/path/to/your/rootcause.yaml \
  rootcause -- rootcause-mcp
```

#### Antigravity CLI / IDE (`.agents/mcp_config.json` or `agy mcp add`)

```bash
agy mcp add rootcause -- \
  uv --directory /path/to/rootcause-mcp run rootcause-mcp --config /path/to/your/rootcause.yaml
```

#### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "rootcause": {
      "command": "uv",
      "args": [
        "--directory",
        "/path/to/rootcause-mcp",
        "run",
        "rootcause-mcp",
        "--config",
        "/path/to/your/rootcause.yaml"
      ]
    }
  }
}
```

### 3. CLI Utilities

```bash
rootcause-mcp --config config.yaml          # Start MCP stdio server (default)
rootcause-mcp serve --config config.yaml    # Explicit serve subcommand
rootcause-mcp validate-config --config config.yaml
rootcause-mcp doctor --config config.yaml   # Check backend connectivity & capabilities
```

Optional extras (install only what you need): `uv sync --extra gcp` (Google ADC), `uv sync --extra aws` (`boto3`), `uv sync --extra remote` (`PyJWT[crypto]` for JWKS), `uv sync --extra eval` (Anthropic SDK for `make eval --runner anthropic`).

---

## MCP Surface

### Tools (All Read-Only)

Every tool is annotated with `readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`, and `openWorldHint=True`.

| Tool | Purpose |
| :--- | :--- |
| `list_services` | List configured services, environments, mapped backends, and supported signal capabilities. |
| `investigate_window` | Fast multi-signal triage snapshot: health status, 5xx ratio, request rate, p95 latency, grouped top errors, sample error/slow trace IDs, and recent deployments. |
| `search_logs` | Query normalized logs across backends with noise filtering, secret redaction, template deduplication, and trace/text/severity filters. |
| `list_error_groups` | Aggregate recurring errors across error trackers and plain-text/structured logs by normalized message template. |
| `query_metrics` | Query normalized `request_rate`, `error_rate`, `latency_p95`, `throttles`, or custom read-only queries with baseline comparison. |
| `inspect_trace` | Retrieve full span waterfall by 32-hex trace ID, identify error/bottleneck spans, and correlate logs across services. |
| `list_deployments` | List recent release/deployment events (version, commit SHA, actor, timestamp) to correlate regressions. |

### Resources

| URI | Description |
| :--- | :--- |
| `service://catalog` | JSON catalog of all configured services, environments, backends, capabilities, and timeouts. |
| `service://{name}/topology` | Detailed backend bindings, selectors, tags, owner, and capabilities for a single service. |

### Prompts

| Prompt | Workflow |
| :--- | :--- |
| `investigate_incident(service, window="30m")` | End-to-end incident triage combining topology, health snapshot, deployments, traces, and logs. |
| `check_post_deploy(service, window="1h")` | Post-release verification comparing error rates, latency, and new error signatures before/after deploy. |
| `diagnose_latency_spike(service, window="30m")` | Separates local slowdowns, downstream bottlenecks, and traffic saturation using metrics and slow traces. |

---

## Adapters & Roadmap

| Adapter | Type ID | Signals Supported | Status |
| :--- | :--- | :--- | :--- |
| **Grafana LGTM** (Loki, Tempo, Prometheus, Grafana Annotations) | `lgtm` | `logs`, `errors`, `metrics`, `traces`, `deployments` | **Ready** |
| **GCP Cloud Logging** (REST v2, ADC `logging.read` via `[gcp]` extra or env token) | `gcp_logging` | `logs`, `errors` | **Ready** |
| **Sentry** (Cloud & Self-Hosted: issues, latest event stacktraces/traces, releases) | `sentry` | `errors`, `deployments` (releases) | **Ready** |
| **AWS CloudWatch** (Lambda logs, API Gateway access logs, Metrics, Alarms via `[aws]` extra) | `aws_cloudwatch` | `logs`, `errors`, `metrics`, `alerts` | **Ready** |
| **GitHub Deployments** (read-only: Actions workflow runs, Releases with notes, Deployments API) | `github` | `deployments` | **Ready** |
| **Remote Streamable HTTP + OAuth 2.0** (RFC 9728 metadata, RFC 7662 introspection, JWKS JWT, static bearer) | — | Hosted MCP HTTP transport + `/healthz` | **Ready** |
| **External Plugins** (GitLab, Octopus Deploy, ArgoCD, Datadog, Cloud Monitoring, Elastic, PagerDuty, …) | *custom* | Any subset of capabilities via `entry_points` | **Extensible** |

---

## Writing a Custom Adapter Plugin

Third-party packages can add new telemetry backends without modifying `rootcause-mcp` by registering an entry point in the `rootcause_mcp.adapters` group. An entry point can be either a `TelemetryAdapter` subclass or a factory callable `(name, BackendConfig, httpx.AsyncClient) -> TelemetryAdapter`:

```toml
# pyproject.toml of your plugin package
[project.entry-points."rootcause_mcp.adapters"]
my_backend = "my_plugin.adapter:MyBackendAdapter"
```

```python
import httpx
from rootcause_mcp.common.enums import AdapterCapability
from rootcause_mcp.common.settings import BackendConfig
from rootcause_mcp.domain.contracts.telemetry_adapter import LogQuery, TelemetryAdapter
from rootcause_mcp.domain.entities.log_entry import LogEntry


class MyBackendAdapter(TelemetryAdapter):
    def __init__(self, name: str, config: BackendConfig, http_client: httpx.AsyncClient) -> None:
        super().__init__(name)
        self.__config = config
        self.__http_client = http_client

    @property
    def backend_type(self) -> str:
        return 'my_backend'

    @property
    def capabilities(self) -> frozenset[AdapterCapability]:
        return frozenset({AdapterCapability.LOGS})

    async def check_connectivity(self) -> bool:
        resp = await self.__http_client.get(f"{self.__config.options['url']}/health")
        return resp.status_code < 500

    async def query_logs(self, query: LogQuery) -> list[LogEntry]:
        ...
```

Unimplemented signal capabilities are automatically skipped by `FanOutService` (graceful degradation).

---

## Evaluation Benchmark

`evals/` contains a reproducible 5-scenario benchmark against the live Docker Compose demo. Each scenario runs the investigating agent inside an isolated temporary directory with access **only** to `rootcause-mcp` (zero access to demo source code or scenario definitions), and scores the diagnosis deterministically against expected root-cause service, error/metric signatures, and 32-hex OpenTelemetry trace IDs.

### Latest Live Results (`--runner claude-cli`, Claude Sonnet 5.5)

Prompts are deliberately neutral: they describe the symptom a user would report, never the category of the cause.

| Scenario | Root Cause Simulated | Result | Score | Duration | Trace ID Cited |
| :--- | :--- | :---: | :---: | :---: | :--- |
| `bad_deploy` | Missing `PAYMENT_SIGNING_KEY_V2` env var after `checkout-service` `v1.4.2` deploy | **PASS** | 100% | 16.0s | `f14568f6eeb28f490bf84184fddaf0b4` |
| `downstream_timeout` | External acquirer gateway timing out at 2600ms (> 2000ms storefront timeout) | **PASS** | 100% | 13.5s | `1ad51f0f341aeacdd6f16e2f557ba883` |
| `latency_regression` | Unindexed sequential scan on `warehouse_stock_ledger` (~1.1s p95, 0% 5xx) | **PASS** | 100% | 19.1s | `315318508d53eb731b4143c4bf8d838a` |
| `poison_payload` | Intermittent `ZeroDivisionError` for `SKU-LEGACY-BUNDLE-99` hidden in probe noise | FAIL | 50% | 22.6s | `5a949338b7992168367c0174632031fe` |
| `traffic_surge` | Flash-sale bot burst hitting 8 req/s HTTP 429 rate limit on `storefront-api` | **PASS** | 100% | 19.9s | `0607d4a592cf9e7e01d66f809e2b41ed` |

**Overall:** `4/5 PASS (90.0%)`.

**Why `poison_payload` failed:** scenarios run back to back against the same stack, and the investigation looked at the last hour. The much louder `bad_deploy` errors from minutes earlier were still in that window, so the agent diagnosed the previous incident instead of the small, input-specific one. This is a known limitation of the harness (no telemetry isolation between scenarios), kept in the results on purpose.

### Running Evaluations Yourself

`pytest` **never** calls external LLM APIs. Evaluations run only via explicit command, display an upfront token/cost estimate, support single-scenario runs, and save JSON + Markdown reports to `evals/results/`:

```bash
# Preview scenarios and estimated cost without running
make eval ARGS='--runner anthropic --dry-run'

# Run a single scenario with Anthropic API (requires ANTHROPIC_API_KEY + `uv sync --extra eval`)
make eval ARGS='--runner anthropic --scenario bad_deploy'

# Or run using local CLI subscriptions ($0 API cost)
make eval ARGS='--runner agy --yes'
make eval ARGS='--runner claude-cli --yes'
```

---

## Remote Deployment (Streamable HTTP + OAuth 2.0)

In addition to local `stdio`, `rootcause-mcp` runs as a stateless **Streamable HTTP** ASGI server protected by OAuth 2.0 (RFC 9728 Protected Resource Metadata + RFC 8707 resource validation + `required_scopes`), with three built-in verification modes:

- `oauth_introspection` — RFC 7662 token introspection with TTL caching (Auth0, Okta, Keycloak, Dex, Entra ID; zero extra dependencies)
- `jwt_jwks` — local RS256/ES256 JWT signature verification via JWKS URI (`uv sync --extra remote`)
- `static_bearer` — constant-time comparison against env-provided bearer tokens

```bash
# Run locally over Streamable HTTP
rootcause-mcp serve \
  --transport streamable-http \
  --host 0.0.0.0 \
  --port 8000 \
  --path /mcp \
  --stateless \
  --config config.remote-oauth.example.yaml

# Or build and run the non-root container image (Cloud Run / Kubernetes / ECS ready)
docker build -t rootcause-mcp:latest .
docker run -p 8000:8000 \
  -v "$(pwd)/config.remote-oauth.example.yaml:/etc/rootcause/config.yaml:ro" \
  -e OAUTH_ISSUER_URL="https://idp.example.com" \
  -e OAUTH_INTROSPECTION_URL="https://idp.example.com/oauth2/introspect" \
  -e OAUTH_CLIENT_ID="rootcause-rs" \
  -e OAUTH_CLIENT_SECRET="change-me" \
  rootcause-mcp:latest
```

Public liveness endpoint: `GET /healthz`. OAuth Protected Resource Metadata: `GET /.well-known/oauth-protected-resource/mcp`.

---

## Configuration & Security

Start from [`config.example.yaml`](config.example.yaml) (Grafana LGTM), [`config.gcp-sentry.example.yaml`](config.gcp-sentry.example.yaml) (GCP Cloud Logging + Sentry), [`config.aws.example.yaml`](config.aws.example.yaml) (AWS CloudWatch), or [`config.remote-oauth.example.yaml`](config.remote-oauth.example.yaml) (Remote Streamable HTTP + OAuth 2.0):

- **Environment variable interpolation:** `${VAR_NAME}` and `${VAR_NAME:-default}` are expanded at load time — never commit tokens or API keys to YAML files.
- **Strictly read-only:** no write, restart, rollback, or mutation endpoints are exposed or invoked.
- **Built-in secret redaction:** `noise_filter.redact_patterns` masks bearer tokens and API keys before returning log snippets to the model.
- **Clean stdio protocol:** all internal diagnostic logs go strictly to `stderr` so `stdout` stays valid JSON-RPC.

---

## Development

```bash
make setup       # Install dependencies with uv and install pre-commit hooks
make test        # Run full pytest suite (enforces >=90% coverage, 100% offline)
make lint        # Run clean-room check, ruff format/check, and isort
make format      # Auto-format with ruff and isort
make pre-commit  # Run all pre-commit hooks across the repository
```

---

## License

[MIT](LICENSE) — created by [Rafael Wielewski](https://github.com/rafaelwielewski).
