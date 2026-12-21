from pydantic import BaseModel, Field

# Conservative USD pricing per 1M tokens (input_usd, output_usd).
MODEL_PRICING_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    'claude-sonnet-5-5': (3.0, 15.0),
    'claude-sonnet-4-5': (3.0, 15.0),
    'claude-sonnet-4': (3.0, 15.0),
    'claude-haiku-4-5': (1.0, 5.0),
    'claude-opus-4-5': (15.0, 75.0),
}
DEFAULT_PRICING_USD_PER_MTOK = (3.0, 15.0)
LOCAL_CLI_RUNNERS = frozenset({'agy', 'claude-cli'})

ESTIMATED_INPUT_TOKENS_PER_TURN = 4500
ESTIMATED_OUTPUT_TOKENS_PER_TURN = 450


class CostEstimate(BaseModel):
    runner: str
    model: str
    num_scenarios: int = Field(ge=1)
    max_turns: int = Field(ge=1)
    max_tokens: int = Field(ge=1)
    estimated_input_tokens: int = Field(ge=0)
    estimated_output_tokens: int = Field(ge=0)
    estimated_cost_usd: float = Field(ge=0.0)
    max_budget_usd: float = Field(ge=0.0)


def lookup_model_pricing(model: str) -> tuple[float, float]:
    normalized = model.strip().lower()
    if normalized in MODEL_PRICING_USD_PER_MTOK:
        return MODEL_PRICING_USD_PER_MTOK[normalized]
    for prefix, pricing in MODEL_PRICING_USD_PER_MTOK.items():
        if normalized.startswith(prefix):
            return pricing
    return DEFAULT_PRICING_USD_PER_MTOK


def compute_actual_cost_usd(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    runner: str = 'anthropic',
) -> float:
    if runner in LOCAL_CLI_RUNNERS:
        return 0.0
    in_price, out_price = lookup_model_pricing(model)
    cost = (input_tokens / 1_000_000.0) * in_price + (output_tokens / 1_000_000.0) * out_price
    return round(cost, 6)


def estimate_run_cost(
    *,
    num_scenarios: int,
    model: str,
    runner: str = 'anthropic',
    max_turns: int = 8,
    max_tokens: int = 2048,
    max_budget_usd: float = 2.0,
) -> CostEstimate:
    typical_turns = min(max_turns, 5)
    est_input = num_scenarios * typical_turns * ESTIMATED_INPUT_TOKENS_PER_TURN
    est_output = num_scenarios * typical_turns * min(max_tokens, ESTIMATED_OUTPUT_TOKENS_PER_TURN)
    est_cost = compute_actual_cost_usd(
        model=model,
        input_tokens=est_input,
        output_tokens=est_output,
        runner=runner,
    )
    return CostEstimate(
        runner=runner,
        model=model,
        num_scenarios=num_scenarios,
        max_turns=max_turns,
        max_tokens=max_tokens,
        estimated_input_tokens=est_input,
        estimated_output_tokens=est_output,
        estimated_cost_usd=round(est_cost, 4),
        max_budget_usd=max_budget_usd,
    )
