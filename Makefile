# Targets from AGENTS.md "Commands". `make help` lists them.
-include .env
export

CATEGORY ?= web

.PHONY: help setup up down portal portal-seed day generate validate deploy grade test test-llm aws-deploy

help: ## list targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

setup: ## venv + dependencies, Docker network ctf-internal, own images
	uv sync
	docker network inspect ctf-internal >/dev/null 2>&1 || docker network create --internal ctf-internal
	docker build -q -f flagloop/flagsvc/Dockerfile -t flagloop/flagsvc .
	docker build -q -f flagloop/validator/solver.Dockerfile -t flagloop/solver .
	docker build -q -f flagloop/validator/tools.Dockerfile -t flagloop/tools .

up: ## start flagsvc locally (Docker)
	uv run flagloop up

down: ## stop flagsvc
	uv run flagloop down

portal: ## run the portal on http://localhost:8000 (login: /login/demo-alice)
	FLAGLOOP_DEMO=1 uv run uvicorn --factory flagloop.portal.app:build_app --reload

portal-seed: ## seed operator-issued portal login links for a live AWS challenge (CHALLENGE_ID=…)
	uv run python -m flagloop.portal.seed --challenge-id $(CHALLENGE_ID)

day: ## full daily loop locally
	uv run flagloop day

generate: ## generate one challenge (CATEGORY=web|crypto)
	uv run flagloop generate --category $(CATEGORY)

validate: ## validate a challenge (DIR=challenges/generated/<id>)
	uv run flagloop validate $(DIR)

deploy: ## deploy a challenge (DIR=…)
	uv run flagloop deploy $(DIR)

grade: ## grade writeups + daily report (DATE=YYYY-MM-DD)
	uv run flagloop grade --date $(DATE)

test: ## all tests (no network, no LLM)
	uv run pytest -q

test-llm: ## live checks against Bedrock: injection corpus through the real grader
	uv run pytest -q -s -m llm

aws-deploy: ## provision or update everything in AWS with boto3 (infra/deploy.py)
	uv run python infra/deploy.py

