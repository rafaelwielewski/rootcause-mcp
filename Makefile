.PHONY: setup lint format clean-room pre-commit test demo-up demo-down chaos eval help

# ==============================================================================
# SETUP
# ==============================================================================

setup:
	uv sync --group dev
	uv run pre-commit install

# ==============================================================================
# QUALITY
# ==============================================================================

clean-room:
	@uv run python scripts/check_clean_room.py --all

lint: clean-room
	@uv run ruff format --check src tests scripts demo
	@uv run ruff check src tests scripts demo
	@uv run isort --check-only src tests scripts demo

format:
	@uv run ruff format src tests scripts demo
	@uv run isort src tests scripts demo

pre-commit:
	@uv run pre-commit run --all-files

# ==============================================================================
# TESTS
# ==============================================================================

test:
	@uv run pytest -vv

# ==============================================================================
# DEMO & EVALUATION (populated in Steps 2-6)
# ==============================================================================

demo-up:
	docker compose -f demo/docker-compose.yaml up -d --build

demo-down:
	docker compose -f demo/docker-compose.yaml down -v

chaos:
	@uv run python demo/services/traffic_and_chaos.py $(ARGS)

eval:
	@uv sync --group dev --extra eval
	@uv run python evals/run_eval.py $(ARGS)

# ==============================================================================
# HELP
# ==============================================================================

help:
	@echo "Setup & Quality:"
	@echo "  make setup       - Install dependencies with uv and configure pre-commit hooks"
	@echo "  make clean-room  - Check tracked files for forbidden reference names"
	@echo "  make lint        - Run clean-room check, ruff format/check, and isort"
	@echo "  make format      - Auto-format code with ruff and isort"
	@echo "  make pre-commit  - Run all pre-commit hooks"
	@echo ""
	@echo "Tests:"
	@echo "  make test        - Run pytest suite (enforces >=90% coverage, never calls external APIs)"
	@echo ""
	@echo "Demo & Evaluation:"
	@echo "  make demo-up     - Start local OpenTelemetry + Grafana LGTM demo stack"
	@echo "  make demo-down   - Tear down local demo stack"
	@echo "  make chaos       - Control demo failure scenarios (ARGS='--scenario bad_deploy')"
	@echo "  make eval        - Estimate cost and run Claude benchmark scenarios"
