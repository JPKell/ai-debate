SHELL := bash
APP := ai-debate
VERSION := $(shell python3 -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
SHA := $(shell git rev-parse --short HEAD)
export APP_VERSION := $(VERSION)-$(SHA)

.PHONY: dev test lint lint-python check ci browser build backup deploy rollback

dev:
	uv run uvicorn app.suite.main:app --reload --host 127.0.0.1 --port 8080

test:
	url="$${TEST_DATABASE_URL:-}"; if [[ -z "$$url" ]]; then url=$$(APP=$(APP) TEST_PG_PORT=55402 ./scripts/test-db.sh); fi; TEST_DATABASE_URL="$$url" uv run pytest -q --tb=short

lint-python:
	uv run ruff check .
	uv run ruff format --check app/suite scripts tests/conftest.py tests/test_suite_*.py

lint: lint-python
	cd web && npm run lint

browser:
	url="$${TEST_DATABASE_URL:-}"; if [[ -z "$$url" ]]; then url=$$(APP=$(APP) TEST_PG_PORT=55402 ./scripts/test-db.sh); fi; TEST_DATABASE_URL="$$url" uv run python scripts/browser_check.py

check:
	uvx --from "git+https://github.com/JPKell/galaxy-standards@conformance-v0.1.11#subdirectory=tools/conformance" suite-conformance .

ci:
	uv sync --frozen
	$(MAKE) lint-python test
	cd web && npm ci --no-audit --no-fund && npm run build && npm test
	uv run app openapi
	uv run python scripts/generate-client.py
	git diff --exit-code docs/api/openapi.json web/src/api.ts
	uv run playwright install chromium
	$(MAKE) browser
	uvx pip-audit --strict --disable-pip --no-deps -r <(uv export --frozen --no-dev --no-emit-project --no-emit-package suite-backend-common --no-emit-package suite-auth --no-emit-package suite-schemas)
	cd web && npm audit --omit=dev --audit-level=high
	$(MAKE) check

build:
	docker compose -f compose.yaml build app

backup:
	docker compose -f compose.yaml run --rm --no-deps app app backup /backup

# Owner approval, provisioning and the reviewed move report are required before first deploy.
deploy: check test build
	docker compose -f compose.yaml run --rm --no-deps app app backup /backup
	docker compose -f compose.yaml up -d
	./scripts/wait-ready.sh
	docker tag $(APP):$(APP_VERSION) $(APP):current

rollback:
	APP_VERSION=previous docker compose -f compose.yaml up -d --no-deps app
