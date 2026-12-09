# Leesburg Verify - common tasks. `make help` lists them.
SHELL := /bin/bash
COMPOSE ?= docker compose
PYTHON_IMAGE := python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
TRIVY_IMAGE ?= aquasec/trivy:latest
ZAP_IMAGE ?= ghcr.io/zaproxy/zaproxy:stable
BASE_URL ?= https://localhost:8443
REPORTS := security-reports
# Override to run without Docker, e.g. PIP_AUDIT="python -m pip_audit"
PIP_AUDIT ?= docker run --rm -v "$(CURDIR)/backend:/src:ro" $(PYTHON_IMAGE) sh -c "pip install -q pip-audit && pip-audit --require-hashes --disable-pip -r /src/requirements.txt"

.PHONY: help up down reset logs seed nightly refresh test e2e lock pin-images security audit-python audit-node trivy zap

help:
	@grep -E '^[a-z0-9-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

up: ## Build and start the demo stack (https://localhost:8443)
	$(COMPOSE) up -d --build --wait

down: ## Stop the stack (keeps data)
	$(COMPOSE) down

reset: ## Stop the stack and delete all demo data
	$(COMPOSE) down -v

logs: ## Follow logs (record IDs only, no patient data)
	$(COMPOSE) logs -f --tail=100

nightly: ## Run the nightly verification now
	$(COMPOSE) exec -T worker python -m app.cli run-nightly

refresh: ## Run the night-before refresh now
	$(COMPOSE) exec -T worker python -m app.cli run-refresh

test: ## Backend tests (needs Postgres; see README "Running the tests")
	cd backend && python -m pytest tests -q -p no:logging

e2e: ## Playwright happy path against a freshly seeded demo stack
	$(COMPOSE) down -v
	$(COMPOSE) up -d --build --wait
	$(COMPOSE) exec -T worker python -m app.cli run-nightly
	cd e2e && npm ci --no-audit --no-fund && npx playwright install chromium && E2E_BASE_URL=$(BASE_URL) npx playwright test

lock: ## Recompile hash-pinned Python requirements
	cd backend && pip-compile --generate-hashes --allow-unsafe -o requirements.txt requirements.in \
	  && pip-compile --generate-hashes --allow-unsafe -o requirements-dev.txt requirements-dev.in

pin-images: ## Print current digests for the base images (paste into the Dockerfiles and compose file)
	@for img in python:3.12-slim-bookworm postgres:16-alpine caddy:2-alpine node:22-alpine; do \
	  docker buildx imagetools inspect $$img --format '{{.Name}}@{{.Manifest.Digest}}'; done

# ---------------------------------------------------------------- security
security: audit-python audit-node trivy zap ## All security checks; fails on any high-severity finding
	@echo "security: all checks passed"

audit-python: ## pip-audit on the hash-pinned requirements (fails on any known vulnerability)
	$(PIP_AUDIT)

audit-node: ## npm audit (fails on high or critical)
	cd frontend && npm audit --audit-level=high
	cd e2e && npm audit --audit-level=high

trivy: ## Trivy: images, Dockerfiles and compose config (fails on high or critical)
	$(COMPOSE) build
	@mkdir -p $(REPORTS)
	for image in $$($(COMPOSE) config --images | sort -u); do \
	  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache $(TRIVY_IMAGE) \
	    image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 --no-progress $$image || exit 1; done
	docker run --rm -v "$(CURDIR):/repo:ro" -v trivy-cache:/root/.cache $(TRIVY_IMAGE) \
	  config --severity HIGH,CRITICAL --exit-code 1 --skip-dirs frontend/node_modules --skip-dirs e2e/node_modules /repo

zap: ## OWASP ZAP baseline scan of the running demo stack (fails on high risk)
	$(COMPOSE) up -d --build --wait
	@mkdir -p $(REPORTS) && chmod 777 $(REPORTS)
	-docker run --rm --network host -v "$(CURDIR)/$(REPORTS):/zap/wrk:rw" $(ZAP_IMAGE) \
	  zap-baseline.py -t $(BASE_URL) -J zap-baseline.json -r zap-baseline.html -I -z "-config connection.sslAcceptAll=true"
	python3 scripts/zap_check.py $(REPORTS)/zap-baseline.json
