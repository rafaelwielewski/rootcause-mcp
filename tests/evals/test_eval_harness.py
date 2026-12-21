import json
from pathlib import Path

from evals.cost_estimator import compute_actual_cost_usd, estimate_run_cost
from evals.grader import grade_response, load_scenarios
from evals.run_eval import (
    ALL_MCP_TOOL_NAMES,
    build_agy_mcp_config,
    build_scenario_prompt,
    EvalReport,
    main,
    parse_agy_json_output,
    parse_claude_cli_json_output,
    RunnerOutcome,
    save_report,
    ScenarioRunResult,
)


def test_should_load_all_five_scenarios_from_yaml() -> None:
    # Given / When
    scenarios = load_scenarios(Path('evals/scenarios.yaml'))

    # Then
    assert [s.id for s in scenarios] == [
        'bad_deploy',
        'downstream_timeout',
        'latency_regression',
        'poison_payload',
        'traffic_surge',
    ]


def test_should_grade_passing_and_failing_incident_diagnoses_deterministically() -> None:
    # Given
    scenarios = {s.id: s for s in load_scenarios(Path('evals/scenarios.yaml'))}
    bad_deploy = scenarios['bad_deploy']

    good_answer = (
        'checkout-service v1.4.2 (commit 8c4d2a1) is failing with PaymentSigningKeyError because '
        'PAYMENT_SIGNING_KEY_V2 is missing for payment_signer_v2. '
        'Correlated trace ID: f6c65022a0c5f555ea7414ebdc8e4913. Recommend rollback to v1.4.1.'
    )
    incomplete_answer = 'storefront-api is returning 502 errors. Needs further investigation.'

    # When
    good_grade = grade_response(bad_deploy, good_answer)
    bad_grade = grade_response(bad_deploy, incomplete_answer)

    # Then
    assert good_grade.passed is True
    assert good_grade.score == 1.0
    assert good_grade.matched_trace_ids == ['f6c65022a0c5f555ea7414ebdc8e4913']

    assert bad_grade.passed is False
    assert bad_grade.score == 0.0


def test_should_estimate_zero_api_cost_for_local_cli_runners_and_positive_for_anthropic() -> None:
    # Given / When
    anthropic_est = estimate_run_cost(num_scenarios=5, model='claude-sonnet-5-5', runner='anthropic')
    agy_est = estimate_run_cost(num_scenarios=5, model='default', runner='agy')
    actual = compute_actual_cost_usd(model='claude-sonnet-5-5', input_tokens=100_000, output_tokens=10_000, runner='anthropic')

    # Then
    assert anthropic_est.estimated_cost_usd > 0.0
    assert agy_est.estimated_cost_usd == 0.0
    assert actual == 0.45


def test_should_parse_agy_and_claude_cli_json_outputs_and_build_isolated_mcp_config(tmp_path: Path) -> None:
    # Given
    agy_stdout = json.dumps(
        {
            'conversation_id': 'conv-1',
            'status': 'SUCCESS',
            'response': 'Root cause is inventory-service.',
            'duration_seconds': 12.5,
            'num_turns': 3,
            'usage': {'input_tokens': 12000, 'output_tokens': 400},
        },
    )
    claude_stdout = json.dumps(
        {
            'result': 'Root cause is storefront-api 429 rate limiting.',
            'duration_ms': 8400,
            'num_turns': 2,
            'total_cost_usd': 0.0,
            'is_error': False,
            'usage': {'input_tokens': 9000, 'output_tokens': 250},
        },
    )

    # When
    agy_outcome = parse_agy_json_output(agy_stdout, fallback_duration=1.0)
    claude_outcome = parse_claude_cli_json_output(claude_stdout, fallback_duration=1.0)
    mcp_cfg = build_agy_mcp_config(tmp_path, tmp_path / 'demo.yaml')

    # Then
    assert agy_outcome.error is None
    assert agy_outcome.num_turns == 3
    assert agy_outcome.input_tokens == 12000
    assert 'inventory-service' in agy_outcome.response_text

    assert claude_outcome.error is None
    assert claude_outcome.duration_seconds == 8.4
    assert '429' in claude_outcome.response_text

    eager_tools = mcp_cfg['mcpServers']['rootcause']['tools']
    assert set(eager_tools.keys()) == set(ALL_MCP_TOOL_NAMES)
    assert all(cfg['eager'] is True for cfg in eager_tools.values())


def test_should_support_dry_run_and_persist_eval_reports_without_calling_external_apis(tmp_path: Path) -> None:
    # Given
    scenarios = load_scenarios(Path('evals/scenarios.yaml'))
    prompt = build_scenario_prompt(scenarios[0], '2026-12-20T21:00:00Z')
    grade = grade_response(
        scenarios[0],
        'checkout-service v1.4.2 PaymentSigningKeyError PAYMENT_SIGNING_KEY_V2 rollback f6c65022a0c5f555ea7414ebdc8e4913',
    )
    est = estimate_run_cost(num_scenarios=1, model='default', runner='agy')
    report = EvalReport(
        generated_at='2026-12-20T21:05:00Z',
        runner='agy',
        model='default',
        total_scenarios=1,
        passed_scenarios=1,
        average_score=1.0,
        total_duration_seconds=10.2,
        total_cost_usd=0.0,
        estimate=est,
        results=[
            ScenarioRunResult(
                scenario_id=scenarios[0].id,
                title=scenarios[0].title,
                started_at='2026-12-20T21:00:00Z',
                runner='agy',
                model='default',
                grade=grade,
                outcome=RunnerOutcome(response_text='ok', num_turns=2, duration_seconds=10.2),
            ),
        ],
    )

    # When
    exit_code = main(['--runner', 'agy', '--scenario', 'bad_deploy', '--dry-run'])
    json_path, md_path = save_report(report, tmp_path)

    # Then
    assert exit_code == 0
    assert 'from_ts="2026-12-20T21:00:00Z"' in prompt
    assert json_path.exists()
    assert md_path.exists()
    assert 'bad_deploy' in md_path.read_text(encoding='utf-8')
