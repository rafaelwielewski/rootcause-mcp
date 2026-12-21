import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

TRACE_ID_RE = re.compile(r'\b[0-9a-f]{32}\b', re.IGNORECASE)


class ScenarioExpectation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    root_cause_service: str = Field(min_length=1)
    cause_groups: list[list[str]] = Field(min_length=1)
    evidence_groups: list[list[str]] = Field(default_factory=list)
    require_trace_id: bool = True


class EvalScenario(BaseModel):
    model_config = ConfigDict(extra='forbid')

    id: str = Field(min_length=1)
    title: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    settle_seconds: int = Field(default=20, ge=0, le=120)
    expected: ScenarioExpectation


class ScenariosFile(BaseModel):
    model_config = ConfigDict(extra='forbid')

    version: int = 1
    scenarios: list[EvalScenario] = Field(min_length=1)


class CheckResult(BaseModel):
    name: str
    passed: bool
    detail: str


class ScenarioGrade(BaseModel):
    scenario_id: str
    title: str
    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    checks: list[CheckResult]
    matched_trace_ids: list[str] = Field(default_factory=list)


def load_scenarios(path: Path | str = Path('evals/scenarios.yaml')) -> list[EvalScenario]:
    raw = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    parsed = ScenariosFile.model_validate(raw)
    return parsed.scenarios


def _match_any_term(text_lower: str, terms: list[str]) -> str | None:
    for term in terms:
        if term.lower() in text_lower:
            return term
    return None


def grade_response(scenario: EvalScenario, response_text: str) -> ScenarioGrade:
    text_lower = response_text.lower()
    checks: list[CheckResult] = []

    expected_service = scenario.expected.root_cause_service
    service_ok = expected_service.lower() in text_lower
    checks.append(
        CheckResult(
            name='root_cause_service',
            passed=service_ok,
            detail=f"Expected service '{expected_service}' {'found' if service_ok else 'missing'} in diagnosis.",
        ),
    )

    for idx, group in enumerate(scenario.expected.cause_groups, start=1):
        matched = _match_any_term(text_lower, group)
        checks.append(
            CheckResult(
                name=f'cause_group_{idx}',
                passed=matched is not None,
                detail=(
                    f"Matched cause keyword '{matched}'." if matched is not None else f'Missing any of cause keywords: {", ".join(group)}.'
                ),
            ),
        )

    for idx, group in enumerate(scenario.expected.evidence_groups, start=1):
        matched = _match_any_term(text_lower, group)
        checks.append(
            CheckResult(
                name=f'evidence_group_{idx}',
                passed=matched is not None,
                detail=(
                    f"Matched evidence '{matched}'." if matched is not None else f'Missing any of evidence markers: {", ".join(group)}.'
                ),
            ),
        )

    trace_ids = sorted(set(match.group(0).lower() for match in TRACE_ID_RE.finditer(response_text)))
    if scenario.expected.require_trace_id:
        checks.append(
            CheckResult(
                name='trace_id_cited',
                passed=len(trace_ids) > 0,
                detail=(f'Cited trace ID(s): {", ".join(trace_ids[:3])}.' if trace_ids else 'No 32-hex OpenTelemetry trace ID cited.'),
            ),
        )

    passed_count = sum(1 for item in checks if item.passed)
    score = round(passed_count / len(checks), 4) if checks else 0.0
    all_passed = all(item.passed for item in checks)
    return ScenarioGrade(
        scenario_id=scenario.id,
        title=scenario.title,
        passed=all_passed,
        score=score,
        checks=checks,
        matched_trace_ids=trace_ids[:5],
    )
