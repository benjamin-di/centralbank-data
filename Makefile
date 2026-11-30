.PHONY: bootstrap check check-fast lock live

bootstrap:
	uv sync --extra mcp --extra dev

lock:
	uv lock

check-fast:
	uv run ruff check src tests
	uv run ruff format --check src tests
	uv run mypy src tests
	git diff --check

check: check-fast
	ENFORCE_SKIP_LEDGER=1 uv run pytest -m "not live" --junitxml=junit-python.xml

live:
	uv run pytest -m live -v
