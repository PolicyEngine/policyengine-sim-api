# Simplified Makefile using docker-compose
.PHONY: help dev up down build test clean logs format check require-ruff-version push-pr-branch changelog changelog-draft

# Load environment variables if .env exists
ifneq (,$(wildcard deployment/.env))
    include deployment/.env
    export
endif

help:
	@echo "PolicyEngine Sim API - Available commands:"
	@echo ""
	@echo "Development (local simulation-executor via docker-compose, port 8082):"
	@echo "  make up [service=x]   - Start services in the background"
	@echo "  make dev              - Start services in the foreground (build + reload)"
	@echo "  make down             - Stop services"
	@echo "  make logs [service=x] - Tail service logs"
	@echo "  make ps               - Show running services"
	@echo ""
	@echo "Testing:"
	@echo "  make test             - Unit tests for all projects and libs"
	@echo "  make test-service service=x - Unit tests for one compose service"
	@echo "  make test-integration - Integration tests (services must be up)"
	@echo "  make test-complete    - Unit + integration (manages services)"
	@echo ""
	@echo "Clients:"
	@echo "  make generate-clients - Regenerate the OpenAPI Python client"
	@echo "  make publish-clients  - Publish the client to PyPI (needs PYPI_TOKEN)"
	@echo ""
	@echo "Maintenance:"
	@echo "  make build            - Build Docker images"
	@echo "  make format           - Format code with ruff"
	@echo "  make check            - CI's ruff checks + Pyright in each package"
	@echo "  make update           - uv lock --upgrade across packages"
	@echo "  make changelog-draft  - Print the CHANGELOG.md section the next release adds"
	@echo "  make changelog        - Build the next release: raise VERSION, build CHANGELOG.md"
	@echo "  make clean            - Remove caches and stop containers"
	@echo "  make push-pr-branch   - Push current branch to origin for a PR"
	@echo ""
	@echo "Deployment is automated via GitHub Actions to Cloud Run and Modal; there is no manual deploy target."

# CI's ruff, read from the lint job's `uv tool install ruff==<version>` step in
# .github/workflows/pr.yml so the two can't drift. A ruff found on PATH may be
# another version, which selects different rules under select = ["ALL"].
RUFF_VERSION := $(shell sed -n 's/.*uv tool install ruff==\([0-9][0-9.]*\).*/\1/p' .github/workflows/pr.yml | head -n 1)
RUFF := uv tool run ruff@$(RUFF_VERSION)

# Development commands
dev:
	docker-compose -f deployment/docker-compose.yml up --build

up:
ifdef service
	docker-compose -f deployment/docker-compose.yml up -d $(service)
else
	docker-compose -f deployment/docker-compose.yml up -d
endif

down:
	docker-compose -f deployment/docker-compose.yml down

logs:
ifdef service
	docker-compose -f deployment/docker-compose.yml logs -f $(service)
else
	docker-compose -f deployment/docker-compose.yml logs -f
endif

# Build commands
build:
	docker-compose -f deployment/docker-compose.yml build --parallel

# Client generation
generate-clients:
	@echo "Generating API clients..."
	@./scripts/generate-clients.sh

publish-clients: generate-clients
	@echo "Publishing API clients to PyPI..."
	@if [ -z "$(PYPI_TOKEN)" ]; then \
		echo "Please set PYPI_TOKEN environment variable"; \
		exit 1; \
	fi
	@PYPI_TOKEN=$(PYPI_TOKEN) ./scripts/publish-clients.sh

# Testing
test:
	@echo "Running unit tests for all projects and libs..."
	@for proj in projects/policyengine-simulation-executor \
		projects/policyengine-simulation-entry \
		projects/policyengine-simulation-gateway \
		libs/policyengine-simulation-contract \
		libs/policyengine-simulation-observability \
		libs/policyengine-simulation-output-files \
		libs/policyengine-simulation-persistence \
		libs/policyengine-fastapi; do \
		echo "Testing $$proj..."; \
		(cd "$$proj" && uv sync --frozen --extra test && uv run --frozen pytest tests/ -v) || exit 1; \
	done
	@echo "✅ All unit tests passed"

test-service:
ifndef service
	@echo "Please specify service: make test-service service=simulation-executor"
else
	docker-compose -f deployment/docker-compose.yml run --rm $(service) sh -c "cd /app/projects/policyengine-$(service) && uv run --frozen --extra test pytest"
endif

# Integration testing
test-integration: generate-clients
	@echo "Running integration tests against local services..."
	@echo "Make sure services are running with 'make up' first!"
	@cd projects/policyengine-apis-integ && \
		uv sync --frozen --extra test && \
		uv run --frozen pytest tests/ -v -m "not requires_gcp"

test-integration-all: generate-clients
	@echo "Running all integration tests against local services..."
	@echo "Make sure services are running with 'make up' first!"
	@echo "Note: Workflow tests will be skipped without GCP credentials"
	@cd projects/policyengine-apis-integ && \
		uv sync --frozen --extra test && \
		uv run --frozen pytest tests/ -v

test-integration-with-services:
	@echo "Starting services and running integration tests..."
	@./scripts/test-integration-local.sh

# Full test suite including integration
test-all: test test-integration
	@echo "✅ All tests passed!"

# Complete test suite with services startup/shutdown
test-complete: test test-integration-with-services
	@echo "✅ All tests including integration passed!"

# Update dependencies
update:
	@echo "Updating dependencies for all packages..."
	@for pyproject in libs/*/pyproject.toml projects/*/pyproject.toml .github/towncrier/pyproject.toml; do \
		if [ -f "$$pyproject" ]; then \
			dir=$$(dirname "$$pyproject"); \
			echo "Updating $$dir..."; \
			(cd "$$dir" && uv lock --upgrade); \
		fi \
	done
	@echo "✅ All dependencies updated"

# Changelog. The versioning job in simulation-deploy.yml builds each release
# after a merge to main; changelog-draft shows what the next one adds. See
# docs/engineering/skills/github-prs.md#changelog-fragments.
changelog:
	.github/scripts/build-changelog.sh

changelog-draft:
	.github/scripts/build-changelog.sh --draft

# Code quality
format: require-ruff-version
	@echo "Formatting code with ruff $(RUFF_VERSION)..."
	@for dir in projects/*/src libs/*/src; do \
		if [ -d "$$dir" ]; then \
			echo "Formatting $$dir..."; \
			$(RUFF) format $$dir; \
		fi \
	done

# Pyright runs in each package's own locked environment, with the version CI
# pins; apis-integ needs the generated client. See
# docs/engineering/skills/type-checking.md.
# The ruff commands are the lint job's, so a passing make check means the job
# passes too.
check: require-ruff-version generate-clients
	@echo "Running code quality checks (ruff $(RUFF_VERSION))..."
	@status=0; \
	$(RUFF) format --check projects/*/src libs/*/src || status=1; \
	$(RUFF) check . || status=1; \
	python3 -m scripts.rules pyright --sync || status=1; \
	exit $$status

require-ruff-version:
	@if [ -z "$(RUFF_VERSION)" ]; then \
		echo "Could not read the ruff version from .github/workflows/pr.yml (uv tool install ruff==<version>)"; \
		exit 1; \
	fi

push-pr-branch:
	@BRANCH=$$(git branch --show-current); \
	if [ -z "$$BRANCH" ]; then \
		echo "Unable to determine current branch"; \
		exit 1; \
	fi; \
	if [ "$$BRANCH" = "main" ]; then \
		echo "Refusing to open a PR from main"; \
		exit 1; \
	fi; \
	REMOTE_URL=$$(git remote get-url origin 2>/dev/null || true); \
	case "$$REMOTE_URL" in \
		*PolicyEngine/policyengine-sim-api* ) ;; \
		* ) echo "Missing canonical origin remote PolicyEngine/policyengine-sim-api"; exit 1 ;; \
	esac; \
	git push -u origin HEAD:$$BRANCH; \
	echo "Create the PR with: gh pr create --draft --repo PolicyEngine/policyengine-sim-api --head $$BRANCH --base main"

# Integration tests
integ-test:
	cd projects/policyengine-apis-integ && uv run --frozen pytest

# Cleanup
clean:
	find . -type d -name "__pycache__" -exec rm -r {} +; \
	find . -name ".coverage" -exec rm -r {} +; \
	find . -name "artifacts" -exec rm -r {} +; \
	find . -name ".pytest_cache" -exec rm -r {} +; \
	find . -name ".venv" -exec rm -r {} +;

	docker-compose -f deployment/docker-compose.yml down -v
	docker system prune -f

# Local development helpers
shell:
ifndef service
	@echo "Please specify service: make shell service=simulation-executor"
else
	docker-compose -f deployment/docker-compose.yml exec $(service) /bin/bash
endif

ps:
	docker-compose -f deployment/docker-compose.yml ps

# Quick command for the simulation executor
dev-sim:
	docker-compose -f deployment/docker-compose.yml up simulation-executor
