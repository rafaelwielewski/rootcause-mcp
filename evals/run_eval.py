import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, UTC
from pathlib import Path
from typing import Any

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from pydantic import BaseModel, Field

from demo.services.traffic_and_chaos import apply_scenario
from evals.cost_estimator import compute_actual_cost_usd, CostEstimate, estimate_run_cost
from evals.grader import EvalScenario, grade_response, load_scenarios, ScenarioGrade
from rootcause_mcp.common.settings import RuntimeSettings

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCENARIOS_PATH = REPO_ROOT / 'evals' / 'scenarios.yaml'
DEFAULT_CONFIG_PATH = REPO_ROOT / 'demo' / 'config.demo.yaml'
DEFAULT_OUTPUT_DIR = REPO_ROOT / 'evals' / 'results'

ALL_MCP_TOOL_NAMES = (
    'list_services',
    'investigate_window',
    'search_logs',
    'list_error_groups',
    'query_metrics',
    'inspect_trace',
    'list_deployments',
)

SYSTEM_PROMPT = (
    'You are an on-call Site Reliability Engineer investigating a live production incident. '
    'Use ONLY the rootcause MCP tools to gather evidence. Do not read local files or run shell commands. '
    'Always inspect the actual error signatures, metrics, traces, and recent deployments before concluding. '
    'In your final answer, clearly state: (1) the root-cause service, (2) the exact root cause and error/metric evidence, '
    '(3) at least one representative 32-hex trace ID when traces exist, and (4) the recommended remediation.'
)


class RunnerOutcome(BaseModel):
    response_text: str
    num_turns: int = 0
    tool_calls: list[str] = Field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    duration_seconds: float = 0.0
    cost_usd: float = 0.0
    error: str | None = None


class ScenarioRunResult(BaseModel):
    scenario_id: str
    title: str
    started_at: str
    runner: str
    model: str
    grade: ScenarioGrade
    outcome: RunnerOutcome


class EvalReport(BaseModel):
    generated_at: str
    runner: str
    model: str
    total_scenarios: int
    passed_scenarios: int
    average_score: float
    total_duration_seconds: float
    total_cost_usd: float
    estimate: CostEstimate
    results: list[ScenarioRunResult]


def build_scenario_prompt(scenario: EvalScenario, started_at_iso: str) -> str:
    return (
        f'{scenario.prompt.strip()}\n\n'
        f'Investigation constraints:\n'
        f'- Use ONLY the MCP tools from the `rootcause` server (do NOT inspect local filesystem or run shell commands).\n'
        f'- The current incident began at {started_at_iso}. Pass `from_ts="{started_at_iso}"` (or `window="1m"`) '
        f'when calling `investigate_window`, `search_logs`, `list_error_groups`, `query_metrics`, and `inspect_trace` '
        f'so you analyze only the active incident. You may still use `window="6h"` for `list_deployments` to view deploy history.\n'
        f'- Include concrete evidence in your answer: affected service name, exact error/metric/span details, '
        f'representative 32-hex trace ID (if available), deployment correlation, and recommended remediation.'
    )


def build_agy_mcp_config(repo_root: Path, config_path: Path) -> dict[str, Any]:
    return {
        'mcpServers': {
            'rootcause': {
                'command': 'uv',
                'args': [
                    '--directory',
                    str(repo_root),
                    'run',
                    'rootcause-mcp',
                    '--config',
                    str(config_path),
                ],
                'tools': {tool_name: {'eager': True} for tool_name in ALL_MCP_TOOL_NAMES},
            },
        },
    }


def parse_agy_json_output(raw_stdout: str, *, fallback_duration: float) -> RunnerOutcome:
    cleaned = raw_stdout.strip()
    if not cleaned:
        return RunnerOutcome(response_text='', duration_seconds=fallback_duration, error='Empty output from agy CLI.')
    data = json.loads(cleaned)
    usage = data.get('usage') or {}
    return RunnerOutcome(
        response_text=str(data.get('response') or ''),
        num_turns=int(data.get('num_turns') or 0),
        input_tokens=int(usage.get('input_tokens') or 0),
        output_tokens=int(usage.get('output_tokens') or 0),
        duration_seconds=round(float(data.get('duration_seconds') or fallback_duration), 3),
        cost_usd=0.0,
        error=None if data.get('status') == 'SUCCESS' else f'agy status={data.get("status")}',
    )


def parse_claude_cli_json_output(raw_stdout: str, *, fallback_duration: float) -> RunnerOutcome:
    cleaned = raw_stdout.strip()
    if not cleaned:
        return RunnerOutcome(response_text='', duration_seconds=fallback_duration, error='Empty output from claude CLI.')
    data = json.loads(cleaned)
    usage = data.get('usage') or {}
    duration_ms = data.get('duration_ms')
    duration_s = (float(duration_ms) / 1000.0) if duration_ms is not None else fallback_duration
    return RunnerOutcome(
        response_text=str(data.get('result') or ''),
        num_turns=int(data.get('num_turns') or 0),
        input_tokens=int(usage.get('input_tokens') or 0),
        output_tokens=int(usage.get('output_tokens') or 0),
        duration_seconds=round(duration_s, 3),
        cost_usd=round(float(data.get('total_cost_usd') or 0.0), 6),
        error=str(data.get('error')) if data.get('is_error') else None,
    )


async def run_with_agy(
    prompt: str,
    *,
    config_path: Path,
    model: str | None,
    timeout_seconds: int = 180,
) -> RunnerOutcome:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='rootcause-eval-agy-') as tmpdir:
        tmp_path = Path(tmpdir)
        agents_dir = tmp_path / '.agents'
        agents_dir.mkdir(parents=True, exist_ok=True)
        mcp_cfg = build_agy_mcp_config(REPO_ROOT, config_path.resolve())
        (agents_dir / 'mcp_config.json').write_text(json.dumps(mcp_cfg, indent=2), encoding='utf-8')

        cmd = [
            'agy',
            '--output-format',
            'json',
            '--dangerously-skip-permissions',
            '--disable-slash-commands',
        ]
        if model and model != 'default':
            cmd.extend(['--model', model])
        cmd.extend(['-p', prompt])

        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            cwd=tmpdir,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        elapsed = round(time.monotonic() - started, 3)
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout).strip()[:500]
            return RunnerOutcome(response_text='', duration_seconds=elapsed, error=f'agy exited {proc.returncode}: {err_msg}')
        return parse_agy_json_output(proc.stdout, fallback_duration=elapsed)


async def run_with_claude_cli(
    prompt: str,
    *,
    config_path: Path,
    model: str | None,
    timeout_seconds: int = 180,
) -> RunnerOutcome:
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix='rootcause-eval-claude-') as tmpdir:
        tmp_path = Path(tmpdir)
        mcp_cfg = {
            'mcpServers': {
                'rootcause': {
                    'command': 'uv',
                    'args': [
                        '--directory',
                        str(REPO_ROOT),
                        'run',
                        'rootcause-mcp',
                        '--config',
                        str(config_path.resolve()),
                    ],
                },
            },
        }
        mcp_file = tmp_path / 'mcp.json'
        mcp_file.write_text(json.dumps(mcp_cfg, indent=2), encoding='utf-8')

        cmd = [
            'claude',
            '-p',
            prompt,
            '--output-format',
            'json',
            '--strict-mcp-config',
            '--mcp-config',
            str(mcp_file),
            '--allowedTools',
            'mcp__rootcause',
        ]
        if model and model != 'default':
            cmd.extend(['--model', model])

        proc = await asyncio.to_thread(
            subprocess.run,
            cmd,
            cwd=tmpdir,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        elapsed = round(time.monotonic() - started, 3)
        if proc.returncode != 0:
            err_msg = (proc.stderr or proc.stdout).strip()[:500]
            return RunnerOutcome(response_text='', duration_seconds=elapsed, error=f'claude exited {proc.returncode}: {err_msg}')
        return parse_claude_cli_json_output(proc.stdout, fallback_duration=elapsed)


async def run_with_anthropic(
    prompt: str,
    *,
    config_path: Path,
    model: str,
    max_turns: int,
    max_tokens: int,
    remaining_budget_usd: float,
) -> RunnerOutcome:
    api_key = os.environ.get('ANTHROPIC_API_KEY')
    if not api_key:
        raise RuntimeError('ANTHROPIC_API_KEY is required when using --runner anthropic.')

    try:
        import anthropic
    except ImportError as exc:
        raise RuntimeError("Optional dependency 'anthropic' is not installed. Run `uv sync --extra eval`.") from exc

    started = time.monotonic()
    total_input = 0
    total_output = 0
    called_tools: list[str] = []
    client_api = anthropic.AsyncAnthropic(api_key=api_key)

    server_params = StdioServerParameters(
        command='uv',
        args=['--directory', str(REPO_ROOT), 'run', 'rootcause-mcp', '--config', str(config_path.resolve())],
    )

    async with Client(server_params) as mcp_client:
        tools_res = await mcp_client.list_tools()
        anthropic_tools = [
            {
                'name': tool.name,
                'description': tool.description or '',
                'input_schema': tool.input_schema,
            }
            for tool in tools_res.tools
        ]

        messages: list[dict[str, Any]] = [{'role': 'user', 'content': prompt}]
        final_text = ''
        turns = 0

        for turn in range(1, max_turns + 1):
            turns = turn
            response = await client_api.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=SYSTEM_PROMPT,
                tools=anthropic_tools,  # type: ignore[arg-type]
                messages=messages,  # type: ignore[arg-type]
            )
            total_input += int(getattr(response.usage, 'input_tokens', 0))
            total_output += int(getattr(response.usage, 'output_tokens', 0))

            cost_so_far = compute_actual_cost_usd(
                model=model,
                input_tokens=total_input,
                output_tokens=total_output,
                runner='anthropic',
            )
            if cost_so_far > remaining_budget_usd:
                return RunnerOutcome(
                    response_text=final_text,
                    num_turns=turns,
                    tool_calls=called_tools,
                    input_tokens=total_input,
                    output_tokens=total_output,
                    duration_seconds=round(time.monotonic() - started, 3),
                    cost_usd=cost_so_far,
                    error=f'Aborted: spent ${cost_so_far:.4f} exceeded remaining budget ${remaining_budget_usd:.4f}.',
                )

            assistant_blocks: list[dict[str, Any]] = []
            tool_uses: list[Any] = []
            text_parts: list[str] = []
            for block in response.content:
                if block.type == 'text':
                    text_parts.append(block.text)
                    assistant_blocks.append({'type': 'text', 'text': block.text})
                elif block.type == 'tool_use':
                    tool_uses.append(block)
                    assistant_blocks.append(
                        {'type': 'tool_use', 'id': block.id, 'name': block.name, 'input': block.input},
                    )

            if text_parts:
                final_text = '\n'.join(text_parts)
            messages.append({'role': 'assistant', 'content': assistant_blocks})

            if not tool_uses or response.stop_reason != 'tool_use':
                break

            tool_results: list[dict[str, Any]] = []
            for tool_use in tool_uses:
                called_tools.append(tool_use.name)
                call_res = await mcp_client.call_tool(tool_use.name, tool_use.input or {})
                payload = call_res.structured_content
                if payload is None:
                    content_str = '\n'.join(getattr(item, 'text', str(item)) for item in call_res.content)
                else:
                    content_str = json.dumps(payload)
                tool_results.append(
                    {
                        'type': 'tool_result',
                        'tool_use_id': tool_use.id,
                        'content': content_str,
                        'is_error': bool(call_res.is_error),
                    },
                )
            messages.append({'role': 'user', 'content': tool_results})

    cost_usd = compute_actual_cost_usd(
        model=model,
        input_tokens=total_input,
        output_tokens=total_output,
        runner='anthropic',
    )
    return RunnerOutcome(
        response_text=final_text,
        num_turns=turns,
        tool_calls=called_tools,
        input_tokens=total_input,
        output_tokens=total_output,
        duration_seconds=round(time.monotonic() - started, 3),
        cost_usd=cost_usd,
    )


def render_markdown_summary(report: EvalReport) -> str:
    lines = [
        f'# RootCause MCP Evaluation Summary ({report.runner} / {report.model})',
        '',
        f'- **Generated at:** {report.generated_at}',
        f'- **Passed:** {report.passed_scenarios}/{report.total_scenarios} (avg score: {report.average_score:.1%})',
        f'- **Total duration:** {report.total_duration_seconds:.1f}s',
        f'- **Total API cost:** ${report.total_cost_usd:.4f}',
        '',
        '| Scenario | Pass | Score | Turns | Duration | Trace Cited |',
        '|----------|------|-------|-------|----------|-------------|',
    ]
    for item in report.results:
        status = 'PASS' if item.grade.passed else 'FAIL'
        trace_str = item.grade.matched_trace_ids[0] if item.grade.matched_trace_ids else '—'
        lines.append(
            f'| `{item.scenario_id}` | {status} | {item.grade.score:.0%} | '
            f'{item.outcome.num_turns} | {item.outcome.duration_seconds:.1f}s | `{trace_str}` |',
        )
    lines.append('')
    return '\n'.join(lines)


def save_report(report: EvalReport, output_dir: Path) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
    json_path = output_dir / f'eval_{ts}_{report.runner}.json'
    md_path = output_dir / 'latest_summary.md'
    json_path.write_text(report.model_dump_json(indent=2), encoding='utf-8')
    md_path.write_text(render_markdown_summary(report), encoding='utf-8')
    return json_path, md_path


def _print_estimate(estimate: CostEstimate, scenarios: list[EvalScenario]) -> None:
    print('=== RootCause MCP Evaluation Plan ===')
    print(f'Runner:          {estimate.runner}')
    print(f'Model:           {estimate.model}')
    print(f'Scenarios ({len(scenarios)}):  {", ".join(s.id for s in scenarios)}')
    print(f'Max turns/case:  {estimate.max_turns}')
    print(f'Max tokens/turn: {estimate.max_tokens}')
    print(f'Est. tokens:     ~{estimate.estimated_input_tokens:,} in / ~{estimate.estimated_output_tokens:,} out')
    if estimate.runner == 'anthropic':
        print(f'Est. API cost:   ~${estimate.estimated_cost_usd:.4f} (hard cap: ${estimate.max_budget_usd:.2f})')
    else:
        print(f'Est. API cost:   $0.00 (local CLI subscription via {estimate.runner})')
    print('=====================================')


async def run_evaluation(args: argparse.Namespace) -> int:
    all_scenarios = load_scenarios(args.scenarios)
    if args.scenario:
        selected = [s for s in all_scenarios if s.id == args.scenario]
        if not selected:
            available = ', '.join(s.id for s in all_scenarios)
            print(f"Unknown scenario '{args.scenario}'. Available: {available}", file=sys.stderr)
            return 2
    else:
        selected = all_scenarios

    runtime = RuntimeSettings()
    resolved_model = args.model or (runtime.eval_model if args.runner in ('anthropic', 'claude-cli') else 'default')
    estimate = estimate_run_cost(
        num_scenarios=len(selected),
        model=resolved_model,
        runner=args.runner,
        max_turns=args.max_turns,
        max_tokens=args.max_tokens,
        max_budget_usd=args.max_budget_usd,
    )
    _print_estimate(estimate, selected)

    if args.dry_run:
        return 0

    if not args.yes:
        answer = input('Proceed with live demo evaluation? [y/N]: ').strip().lower()
        if answer not in ('y', 'yes'):
            print('Cancelled.')
            return 0

    results: list[ScenarioRunResult] = []
    spent_usd = 0.0
    total_started = time.monotonic()

    try:
        for scenario in selected:
            print(f'\n--> [{scenario.id}] Applying chaos scenario: {scenario.title}')
            # Pause briefly before marking started_at so previous scenario traces finish flushing.
            status_msg = await apply_scenario(scenario.id)
            print(f'    {status_msg}')
            started_at_iso = datetime.now(UTC).isoformat().replace('+00:00', 'Z')
            settle = args.settle_seconds if args.settle_seconds is not None else scenario.settle_seconds
            if settle > 0:
                print(f'    Waiting {settle}s for telemetry (Loki/Tempo/Prometheus) to populate...')
                await asyncio.sleep(settle)

            prompt = build_scenario_prompt(scenario, started_at_iso)
            print(f'    Running investigation via {args.runner}...')
            if args.runner == 'agy':
                outcome = await run_with_agy(
                    prompt,
                    config_path=Path(args.config),
                    model=resolved_model,
                )
            elif args.runner == 'claude-cli':
                outcome = await run_with_claude_cli(
                    prompt,
                    config_path=Path(args.config),
                    model=resolved_model,
                )
            else:
                remaining = max(0.0, args.max_budget_usd - spent_usd)
                outcome = await run_with_anthropic(
                    prompt,
                    config_path=Path(args.config),
                    model=resolved_model,
                    max_turns=args.max_turns,
                    max_tokens=args.max_tokens,
                    remaining_budget_usd=remaining,
                )

            spent_usd += outcome.cost_usd
            grade = grade_response(scenario, outcome.response_text)
            results.append(
                ScenarioRunResult(
                    scenario_id=scenario.id,
                    title=scenario.title,
                    started_at=started_at_iso,
                    runner=args.runner,
                    model=resolved_model,
                    grade=grade,
                    outcome=outcome,
                ),
            )
            verdict = 'PASS' if grade.passed else 'FAIL'
            print(
                f'    Result: {verdict} (score={grade.score:.0%}, turns={outcome.num_turns}, duration={outcome.duration_seconds:.1f}s)',
            )
            for chk in grade.checks:
                marker = 'ok' if chk.passed else 'MISS'
                print(f'      [{marker}] {chk.name}: {chk.detail}')
            if outcome.error:
                print(f'      [ERROR] {outcome.error}')
    finally:
        print('\n--> Resetting demo stack back to normal baseline...')
        await apply_scenario('normal')

    passed_count = sum(1 for item in results if item.grade.passed)
    avg_score = round(sum(item.grade.score for item in results) / len(results), 4) if results else 0.0
    report = EvalReport(
        generated_at=datetime.now(UTC).isoformat().replace('+00:00', 'Z'),
        runner=args.runner,
        model=resolved_model,
        total_scenarios=len(results),
        passed_scenarios=passed_count,
        average_score=avg_score,
        total_duration_seconds=round(time.monotonic() - total_started, 3),
        total_cost_usd=round(spent_usd, 6),
        estimate=estimate,
        results=results,
    )
    json_path, md_path = save_report(report, Path(args.output_dir))
    print(f'\nSaved report to {json_path}')
    print(f'Saved summary to {md_path}')
    print(f'Overall: {passed_count}/{len(results)} passed (avg score: {avg_score:.1%})')
    return 0 if passed_count == len(results) else 1


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='Run rootcause-mcp incident investigation evaluations.')
    parser.add_argument('--scenario', help='Run only a single scenario ID (e.g. bad_deploy).')
    parser.add_argument(
        '--runner',
        choices=('anthropic', 'agy', 'claude-cli'),
        default='anthropic',
        help='Execution backend: anthropic API, local agy CLI, or local claude CLI.',
    )
    parser.add_argument('--model', default=None, help='Model name override (defaults to EVAL_MODEL for anthropic and claude-cli).')
    parser.add_argument('--max-turns', type=int, default=8, help='Maximum agent turns per scenario (anthropic runner).')
    parser.add_argument('--max-tokens', type=int, default=2048, help='Maximum output tokens per turn (anthropic runner).')
    parser.add_argument('--max-budget-usd', type=float, default=2.0, help='Hard USD cap for anthropic API runs.')
    parser.add_argument('--settle-seconds', type=int, default=None, help='Override telemetry settle wait time.')
    parser.add_argument('--scenarios', default=str(DEFAULT_SCENARIOS_PATH), help='Path to scenarios YAML file.')
    parser.add_argument('--config', default=str(DEFAULT_CONFIG_PATH), help='Path to rootcause-mcp YAML config.')
    parser.add_argument('--output-dir', default=str(DEFAULT_OUTPUT_DIR), help='Directory to write evaluation reports.')
    parser.add_argument('--yes', action='store_true', help='Skip interactive confirmation prompt.')
    parser.add_argument('--dry-run', action='store_true', help='Print scenarios and cost estimate without running.')
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return asyncio.run(run_evaluation(args))


if __name__ == '__main__':
    raise SystemExit(main())
