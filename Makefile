.PHONY: sync lint test check licenses web image

sync:
	uv sync
	cd apps/portal_web && pnpm install

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy packages apps
	uv run lint-imports

test:
	uv run pytest -q
	cd apps/portal_web && pnpm test

licenses:
	uv run python tools/license_gate/check.py python
	python3 tools/license_gate/check.py npm

web:
	cd apps/portal_web && pnpm typecheck && pnpm build

check: lint test licenses web

image:
	uv build --all-packages -o dist/
	docker build -f deploy/litellm/Dockerfile -t gateway-litellm:dev .
