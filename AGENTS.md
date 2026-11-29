# AGENTS.md – working instructions for coding agents

Applies to all AI agents in this repo (Claude 1, Claude 2, …).
**Read `TRACK.md` first.** It says which track this checkout belongs to (A or B). It is local and gitignored, one per checkout. If it's missing, ask your human which track you are and create it from `TRACK.example.md`. Everything below that says "your track" means the track in `TRACK.md`.

**Then read `wiki/PROJECT.md` before your first task.** It contains the scope, architecture, interfaces and the file-by-file status of the code base (§6). Below, `PROJECT.md` always means `wiki/PROJECT.md`. The wiki index [`wiki/README.md`](wiki/README.md) links every page: how the running system works (`how-it-works.md`), how to run/deploy/debug it (`operations.md`) and **all open work (`TODO.md`)**.

---

## Context in brief

- hackaTUM 2026, **submission Sun 29.11., 10:00**. We are building a prototype, not a product.
- Team: 2 humans + 2 agents in two tracks: **A** = generator/validator/deploy, **B** = portal/grader/adapter.
- Runs on AWS: Lambdas for generator, portal, grader, adapter; one EC2 with Docker for validator, deployer, `flagsvc` and the live challenges (`PROJECT.md` §5.1). **No CTFd.**
- **Account limits** (hackathon AWS account, `PROJECT.md` §5.1): Bedrock only Claude Haiku 5.5 + Amazon Nova via Converse (no Sonnet, no DeepSeek, no Mantle/Anthropic SDK). No CloudFormation/SAM, ACM, Route 53, ELB, Cognito, SES, Budgets. IAM role names must not start with `hackatum`; S3 buckets need `LocationConstraint=eu-central-1`.
- The **demo path** (one daily loop end to end) must always work on `main`.
- The repo contains **intentionally vulnerable code**, but only under `challenges/` and `flagloop/generator/templates/`. Everything else must be secure.
- **Feature freeze: Sat 28.11., 23:00.** After that, bug fixes only.

## Priorities (in this order)

1. Don't break the demo path
2. Stick to the interfaces (`flagloop/schemas/`)
3. Security rules (below)
4. Simplicity
5. Completeness

---

## Tech stack

- Python ≥ 3.14 (`.python-version`), dependencies in `pyproject.toml` + `uv.lock` (uv). Challenge and solver images stay on `python:3.12-slim` (`PROJECT.md` §7.3)
- Pydantic v2 for **all** data structures that flow between modules
- FastAPI + React for the portal and dashboard, with a Jinja2 fallback; on Lambda via Mangum
- LLM via the Amazon Bedrock Converse API (boto3), only through `flagloop/llm.py`. Allowed models: Claude Haiku 5.5, Amazon Nova
- AWS: Lambda (+ Function URLs), EC2, S3, DynamoDB, SQS, EventBridge Scheduler, SSM, boto3; provisioning with the boto3 script `infra/deploy.py`
- Docker + Caddy on the EC2 · `challenge.yml` as a file format only (ctfcli-compatible), no CTFd
- pytest

## Commands

> Target state. Whoever needs a target first adds it to the `Makefile`.

| Command | Purpose |
|---|---|
| `make help` | list all targets |
| `make setup` | venv + dependencies, create Docker network `ctf-internal`, build `flagloop/flagsvc` + `flagloop/solver` |
| `make up` / `make down` | start/stop `flagsvc` locally (Docker) |
| `make portal` | portal on http://localhost:8000 with demo users (`/login/demo-alice`, `/login/demo-teacher`) |
| `make day` | full daily loop locally: adapter → generator → validator → (approval) → deploy |
| `make generate CATEGORY=web` | generate one challenge only |
| `make validate DIR=challenges/generated/<id>` | validate only |
| `make deploy DIR=…` | deploy only |
| `make grade DATE=YYYY-MM-DD` | grade writeups + build the daily report |
| `make test` | all tests (no network, no Docker, no LLM) |
| `make test-llm` | live LLM checks against Bedrock (`pytest -m llm`), e.g. the prompt-injection corpus |
| `make aws-deploy` | `infra/deploy.py` (boto3, idempotent): S3, DynamoDB, SQS, IAM roles, Lambdas + Function URL, schedule, EC2. `--code-only` updates just the Lambda code |

---

## Repo layout & ownership

| Path | Track | Note |
|---|---|---|
| `flagloop/schemas/` | A+B | **Contract.** Change only after both humans agree; update the examples in `PROJECT.md` and the tests along with it |
| `flagloop/llm.py`, `models.toml`, `storage.py`, `config.py` | A+B | shared; coordinate changes briefly |
| `infra/` | A+B | `deploy.py` (boto3) + EC2 bootstrap; coordinate changes briefly |
| `wiki/` | A+B | `PROJECT.md` (plan, contracts, file status), `generation.md` (long-term design) |
| `TRACK.md` | – | local, gitignored: this checkout's track; template in `TRACK.example.md` |
| `flagloop/generator/`, `validator/`, `deployer/`, `flagsvc/`, `worker.py`, `cli.py` | A | |
| `flagloop/generator/templates/_base/` | A | fixed flag middleware; the LLM must never change it |
| `flagloop/portal/`, `grader/`, `adapter/` | B | |
| `challenges/generated/` | A (writes) | output, don't edit by hand |
| `runs/` | – | LLM logs, gitignored (in AWS: S3 `runs/`) |
| `tests/` | owner of the tested module | no network, no Docker, no LLM in `make test` |
| `tests/injection/` | B | prompt-injection corpus |

Open work lives in **one place: [`wiki/TODO.md`](wiki/TODO.md)**, split into track A, track B, shared and team. Don't add `TODO` comments to code; add an item there instead (a short code comment may point to it). When an item is done, delete it from `TODO.md` and document the result in `wiki/how-it-works.md` or `wiki/operations.md`.

**Work only in your own track's paths** (track from `TRACK.md`). For changes outside them, check briefly with your human.

---

## Rules for LLM calls in code

- **One entry point:** `flagloop/llm.py` (client, model choice, retries, refusal fallback, logging). No direct SDK or Bedrock call anywhere else.
- **Models from `flagloop/models.toml`** (task → model, `PROJECT.md` §5.2), overridable via env `FLAGLOOP_MODEL_<TASK>` (e.g. `FLAGLOOP_MODEL_GENERATOR`, `FLAGLOOP_MODEL_GRADER`). Never put model IDs in code.
- **Prompts as files:** `flagloop/<module>/prompts/*.md`, not inline in Python code.
- **Structured output:** tool use/JSON, validated immediately with Pydantic. On failure, **one** retry with the error message, then raise.
- **Refusals:** a Converse `stopReason` of `content_filtered` / `guardrail_intervened` counts as a refusal; `llm.py` then switches to the task's `fallback` model. State the teaching context clearly in the prompt (practice CTF for a university course, fictional system).
- **`maxTokens` always explicit** (per task in `models.toml`): unset reserves the model maximum and causes throttling.
- **Logging:** every call goes to `runs/<date>/<module>-<time>.json` (prompt, response, duration, tokens), locally in the repo, in AWS in S3 under the same path. This matters for debugging and for the demo ("this is how the generator decided").
- **No keys in code.** Locally `.env`; in AWS IAM roles (Bedrock needs no API key) and SSM Parameter Store.

---

## Security rules (non-negotiable)

1. **Generated code never runs on the host.** This applies to challenge code *and* `solve.py`, not even "quickly for testing". Only in a container. Never in a Lambda either: Lambdas create and read code as text only.
2. **Start containers only via the shared helper** (`flagloop/validator/docker_run.py`). Required flags:
   ```
   --read-only --tmpfs /tmp
   --cap-drop ALL --security-opt no-new-privileges
   --pids-limit 128 --memory 256m --cpus 0.5
   --user 1000:1000
   --network ctf-internal
   ```
3. **Never** `--privileged`, `--network host`, the Docker socket or host directories in challenge or solver containers. On the EC2 additionally: IMDSv2 with hop limit 1, instance role with minimal rights only (SQS, own S3 prefixes, DynamoDB status).
4. **Intentional vulnerabilities only** under `challenges/` and `flagloop/generator/templates/` (but never in `templates/_base/`). The platform code must be secure:
   - validate input with Pydantic
   - Jinja2 autoescape on
   - no SQL string concatenation
   - no `eval`/`exec`/`pickle`/`yaml.load` on user data
   - file uploads: size limit, text/Markdown only, never execute
   - flag submission: rate limit per user and challenge, MAC compared with `hmac.compare_digest`
5. **Writeups are untrusted input, for the grader LLM too.**
   - wrap the content in `<writeup>…</writeup>` and mark it clearly as data in the prompt
   - never put writeup text into the system prompt
   - accept only structured output, clamp scores server-side to 0–4
   - `solved` and `foreign_flag` come exclusively from the portal's flag check (DynamoDB)
   - suspected injection → `suspected_injection: true`, don't apply the score automatically
6. **Flags:** production flags are never stored, committed or logged (neither `runs/` nor CloudWatch). Only `flagsvc` computes them, the portal verifies them by MAC (`PROJECT.md` §7.2). The flag secret exists only in SSM, `flagsvc` and the portal, never in a challenge container or a prompt.
7. **Secrets** locally only in `.env` (gitignored, keep `.env.example` up to date), in AWS only in SSM Parameter Store.

---

## Rules for generator, templates and prompts (track A)

- **Template-first:** the LLM varies story, code, filters and twist within a template and doesn't invent architecture.
- **Exactly one intended vulnerability** per challenge, with exactly one CWE in `meta.json`.
- Follow the flag and `solve.py` contracts from `PROJECT.md` §7.2–7.3 strictly. Service challenges use only `FLAG_MARKER` from env and let the middleware from `templates/_base/` insert the flag; static challenges read `FLAG` in `gen.py`.
- **Reproducible builds:** pinned base images (e.g. `python:3.12-slim`), pinned package versions, no downloads at runtime.
- Challenges need **no outbound network**.
- Goal: 20–45 minutes solving time, difficulty 1–5.
- Every new template variant must pass the validator (V1–V6) green before it is merged.

## Rules for grader and adapter (track B)

- Rubric and scale exactly as in `PROJECT.md` §9.
- Feedback: one short paragraph per criterion (root cause found, exploit explained, impact, mitigation correctly found, clarity); concrete, encouraging, in English, never reveals future challenges.
- `mitigation_correct` and the teacher numbers are computed server-side (`PROJECT.md` §9), not by the LLM.
- Adapter decisions come first from the rules in §10 (hard parameters), then the LLM phrases the `rationale`.
- Every new injection technique we find becomes a test case in `tests/injection/`.

---

## Way of working

- **Small steps.** After each step the state runs.
- **Keep Lambda handlers thin.** The logic lives in plain functions that the CLI calls too. Test locally, not in AWS.
- **Before every commit:** `make test` (at least schema and validator tests green).
- **Commits:** Conventional Commits with scope, e.g. `feat(validator): random flag secret per run`.
- **Branches:** `track-a/<topic>`, `track-b/<topic>`. `main` is always demo-ready; merge only with green `make test`.
- **Timebox:** if you're stuck after ~30 minutes or 3 attempts, stop and report: what you tried, what's blocking, your proposal.
- **Dependencies:** only when needed. Then add them to `pyproject.toml` and justify them in the commit.
- **No big refactorings.** Better ugly and working than pretty and half done.
- **Status:** after finishing a task, remove it from `wiki/TODO.md`, document it (`how-it-works.md` / `operations.md`), and update your row in the status board (`PROJECT.md` §17) and the file status in §6.
- **Language:** English everywhere in the repo: code, identifiers, commits, docs, prompts, feedback texts and UI.

## Definition of done

- [ ] runs via a `make` target or the CLI
- [ ] inputs/outputs schema-compliant (`flagloop/schemas/`)
- [ ] at least one happy-path test; for validator, grader and flag check also a negative test
- [ ] no secrets, no production flags in the diff
- [ ] item removed from `wiki/TODO.md`, result documented in the wiki, status board updated

## Don't

- Pwn/binary challenges, Kubernetes/ECS, CTFd or other CTF platforms, scoreboard/ranking, self-signup/SSO
- AWS services the account denies: CloudFormation/SAM, Bedrock Mantle (Anthropic SDK), Sonnet/Opus, ACM, Route 53, ELB, Cognito, SES, Budgets
- change schemas without agreement
- add new features after the feature freeze
- make assumptions about the other track: ask instead
