from mcp.server.mcpserver import MCPServer

from rootcause_mcp.presentation.mcp.server import MCPContainer


def register_prompts(server: MCPServer[MCPContainer]) -> None:
    @server.prompt(
        name='investigate_incident',
        title='Investigate Production Incident',
        description='Step-by-step read-only incident triage workflow across health metrics, error groups, traces, logs, and deployments.',
    )
    def investigate_incident(service: str, window: str = '30m') -> str:
        return (
            f'Investigate a production incident affecting service "{service}" over the last "{window}".\n\n'
            'Follow this read-only workflow:\n'
            f'1. Read the `service://{service}/topology` resource (or call `list_services`) to see mapped backends and capabilities.\n'
            f'2. Call `investigate_window(service="{service}", window="{window}")` to get a multi-signal health snapshot '
            '(status, error rate, p95 latency, top error patterns, sample trace IDs, and recent deployments).\n'
            f'3. Check whether error or latency changes align with recent deployments. If none appear in the snapshot, '
            f'call `list_deployments(service="{service}", window="6h")`.\n'
            f'4. Drill down into representative `sample_trace_ids` with `inspect_trace` and use `list_error_groups` / `search_logs` '
            'to confirm the failing component and exact error signature.\n'
            '5. If stacktraces identify a failing file/line or deployments pinpoint a suspect `commit_sha`, inspect the code '
            'or commit diff in your local workspace or code-host MCP (using the service `repository` metadata if configured).\n'
            '6. Summarize: root cause, blast radius (affected services), concrete evidence (trace IDs, error templates, '
            'deployment version/commit/timestamp), and recommended mitigation (rollback vs. configuration/code fix).'
        )

    @server.prompt(
        name='check_post_deploy',
        title='Check Post-Deploy Health',
        description='Verify whether a recent deployment introduced error regressions, latency degradation, or new error signatures.',
    )
    def check_post_deploy(service: str, window: str = '1h') -> str:
        return (
            f'Perform a post-deploy health check for service "{service}" over "{window}".\n\n'
            'Follow this read-only workflow:\n'
            f'1. Call `list_deployments(service="{service}", window="6h")` to identify the latest release version, commit, '
            'actor, and deployment timestamp.\n'
            f'2. Call `investigate_window(service="{service}", window="{window}")` to check overall health status and recent errors.\n'
            f'3. Call `query_metrics` for `error_rate`, `latency_p95`, and `request_rate` on "{service}" over "{window}" '
            'to compare behavior before and after the deployment timestamp.\n'
            f'4. Call `list_error_groups(service="{service}", window="{window}")` to detect newly introduced error patterns '
            'and inspect one failing trace with `inspect_trace` if errors are present.\n'
            '5. Conclude with a clear verdict (healthy, degraded, or rollback recommended) backed by timestamps, metrics, and trace IDs.'
        )

    @server.prompt(
        name='diagnose_latency_spike',
        title='Diagnose Latency Spike',
        description='Isolate whether elevated latency comes from the service itself, a slow downstream dependency, or traffic saturation.',
    )
    def diagnose_latency_spike(service: str, window: str = '30m') -> str:
        return (
            f'Diagnose a latency spike on service "{service}" over the last "{window}".\n\n'
            'Follow this read-only workflow:\n'
            f'1. Call `investigate_window(service="{service}", window="{window}")` to inspect p95 latency, error rate, '
            'and slow `sample_trace_ids`.\n'
            f'2. Call `query_metrics` for `latency_p95`, `request_rate`, and `error_rate` on "{service}" over "{window}" '
            'to distinguish a traffic surge/rate-limiting event from a pure latency regression.\n'
            '3. Call `inspect_trace` on the slowest `sample_trace_ids` to pinpoint the bottleneck span and determine whether '
            'latency is spent locally or waiting on a downstream service.\n'
            f'4. Call `search_logs(service="{service}", window="{window}", severity="warn")` and '
            f'`list_deployments(service="{service}", window="6h")` to correlate with timeouts, retries, or recent deploys.\n'
            '5. Report the bottleneck span/dependency, timeline, supporting trace IDs, and recommended remediation.'
        )
