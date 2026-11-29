# flagloop

**A new, automatically verified CTF challenge every day. The writeups from the previous day decide its topic and difficulty.**

flagloop is a prototype built at hackaTUM 2026. It is meant for university security courses. An LLM generates a small vulnerable application from a template. A validator proves that the application can be exploited, and only in the intended way. A tutor approves it, and students attack it. Each student then gets personal rubric feedback on their writeup, and the next day's challenge adapts to what the cohort did and did not understand.

> This repository is a snapshot of the code at submission time. Internal planning documents are not included.

---

## Why

- **Security is learned by doing**, but good challenges take staff hours to build. So tasks get recycled for years, and their solutions circulate.
- **Writeups get almost no individual feedback.** Hundreds of submissions are too many for the tutors.
- **Teachers can't see which concepts fail.** A student may understand the root cause but not name a working fix, and the teacher doesn't find out.

## The daily loop

```
 ┌────────────┐    ┌────────────┐    ┌──────────────┐    ┌────────────┐
 │ Generator  │ →  │ Validator  │ →  │ Tutor        │ →  │ Deploy     │
 │ LLM +      │    │ exploit    │    │ approval     │    │ EC2 +      │
 │ templates  │    │ gets flag? │    │ (dashboard)  │    │ Docker     │
 └─────▲──────┘    └────────────┘    └──────────────┘    └─────┬──────┘
       │ next day                                              │
 ┌─────┴──────┐    ┌────────────┐    ┌──────────────┐          │
 │ Adapter    │ ←  │ Daily      │ ←  │ Grader       │ ←  students solve,
 │ rules+LLM  │    │ report     │    │ rubric +     │    submit flag + writeup
 └────────────┘    └────────────┘    │ feedback     │
                                     └──────────────┘
```

1. **Generate.** The generator takes a template (for example a Flask app with SQL injection, or a CBC padding oracle). The LLM varies the story, the data, the code details and the twist. It does not invent the architecture. Every challenge has exactly one intended vulnerability with one CWE.
2. **Validate.** Generated code runs only in hardened Docker containers. The checks:
   - the challenge builds and starts;
   - the generated `solve.py` gets a valid flag against a flag service with a random secret;
   - no flag leaks into the handout;
   - off-the-shelf tools (ffuf, sqlmap) find no unintended way in;
   - a second LLM reviews the code for unintended vulnerabilities that are more serious than the intended one;
   - the challenge isn't too similar to recent ones.

   A draft that fails goes back to the generator together with the exact failed checks.
3. **Approve and deploy.** The tutor sees the validated challenge on a dashboard and approves it. The worker then starts the challenge container behind Caddy.
4. **Solve.** Each student gets a personal launch link. Flags are minted per student, so a shared flag is detected as "generated for someone else".
5. **Grade.** The student uploads a Markdown writeup. An LLM grades it on a five-criterion rubric and writes one feedback paragraph per criterion. The writeup is treated as untrusted input: an injection screen runs first, and scores are clamped on the server.
6. **Adapt.** A daily report aggregates solve rate, rubric averages and misconceptions. Fixed rules decide the next difficulty and topic, and the LLM only phrases the rationale ("Why this challenge today").

## Features

**For students**
- A task sheet whose detail depends on the tier (easy / medium / hard), plus a sanitized code handout (`code.zip`)
- Hints that unlock in order; the last one quotes the essential lines of `app.py`
- Flag submission, rate-limited per user and challenge
- A writeup form with guiding sections (root cause, exploit, impact, mitigation) and an optional upload of the student's own `solve.py`
- An "I give up" flow: it first offers the next hint, and on a second click reveals an abstract solution outline
- A learning profile with the history of all submissions and feedback

**For tutors**
- A dashboard with the challenge lifecycle: approve, start, stop, reboot, end now
- Per-challenge numbers: flags generated, writeups, writeups with a valid flag, writeups with a correct mitigation, foreign flags, writeups suspected of prompt injection
- An LLM summary of the cohort's knowledge gaps and the recommendation for the next lesson
- A "fast-forward day" button that runs the whole loop on demand for demos
- Downloads of each challenge's full source, reference `solve.py` and task description

## Architecture

| Component | Runs on | Code |
|---|---|---|
| Portal (students + tutor dashboard) | AWS Lambda + Function URL (FastAPI via Mangum, React bundle with a Jinja2 fallback) | `flagloop/portal/`, `frontend/` |
| Generator | Lambda (async) | `flagloop/generator/` |
| Grader | Lambda (async, one writeup per call) | `flagloop/grader/` |
| Daily report + adapter | Lambda, triggered by EventBridge Scheduler at 02:00 | `flagloop/adapter/`, `flagloop/grader/report.py` |
| Worker: validator, deployer, flag service | one EC2 host with Docker, Caddy and systemd | `flagloop/worker.py`, `flagloop/validator/`, `flagloop/deployer/`, `flagloop/flagsvc/`, `infra/ec2/` |
| State | DynamoDB, single table | `flagloop/portal/repo.py` |
| Files | S3: challenge files, writeups, grades, reports, LLM call logs | `flagloop/storage.py` |
| Jobs | SQS (validate, deploy and control jobs, plus a dead-letter queue) | `flagloop/schemas/jobs.py` |
| LLM | Amazon Bedrock Converse API: Claude Haiku and Amazon Nova | `flagloop/llm.py`, `flagloop/models.toml` |

The Lambdas only produce and read code as text. Generated challenge code and generated `solve.py` scripts never run on the host, and never in a Lambda: they run only in containers on the EC2 worker.

### Challenge lifecycle

```
generating ─▶ validating ─▶ awaiting_approval ─▶ (approve) ─▶ deploying ─▶ live ─▶ stopped / retired
                 │
                 └─ failed check ─▶ back to the generator with the errors (max. 2 pass-backs), then dropped
```

When the worker starts, it restores every live challenge, and a watchdog replaces containers that died or fail their health check. After an EC2 reboot the challenges come back on their own.

## Validator checks

| Check | What it proves |
|---|---|
| **V1** | `challenge.yml` and `meta.json` are schema-valid, the required files are present, the flag middleware is unchanged (hash), and the student-visible text contains no spoilers |
| **V2** | `docker build` succeeds |
| **V3** | The container starts and answers its health check |
| **V4** | The generated `solve.py` prints a flag that is valid for a **random per-run secret** (so it can't hard-code a flag) |
| **V5** | No flag or flag marker in the description, the handout or the start page |
| **V6** | Triviality. **L0:** `/flag`, `/.git/`, `/.env` and marker reflection return no flag. **L1:** ffuf and sqlmap find no unintended way in |
| **V7** | An LLM security review finds no more serious unintended vulnerability |
| **V9** | Not a repeat: fingerprint, word-3-gram overlap, embeddings, and an LLM judge for the borderline cases |

## Flags

A flag looks like `flagloop{<ts><actor><mac>}`. The MAC is `HMAC-SHA256(secret, challenge_id | ts | actor)`, truncated to 64 bits.

- Flags are **never stored**. The portal checks a submitted flag by recomputing its MAC.
- A challenge only knows a random `FLAG_MARKER`. A fixed middleware, which the LLM is not allowed to change, replaces the marker in every response with a fresh flag for the requesting student.
- The flag secret lives only in the flag service and the portal, and never in a challenge container or an LLM prompt. Each container holds only a per-challenge key, so code execution inside challenge X can only mint flags for X.
- When a student submits a valid flag that was minted for someone else, it is counted as a *foreign flag*, not as a solve.

## Writeup rubric

Each criterion is scored 0–4: **root cause**, **exploitation**, **impact**, **mitigation**, **clarity**. A mitigation score of 3 or more counts as a "correct mitigation" in the teacher numbers. `solved` and `foreign_flag` always come from the portal's own flag check, never from the LLM.

## Adaptation rules

| Signal in the daily report | Next challenge |
|---|---|
| solve rate > 0.8 and median < 15 min | difficulty +1 |
| solve rate < 0.3 | difficulty −1, free hint |
| average mitigation score < 2 | "fix" mode (planned; for now a "break" challenge with a note) |
| misconceptions present | addressed in the next challenge's twist and description |
| no activity | parameters unchanged |

Difficulty moves along a ladder of templates. SQL injection covers difficulty 1–2 and the CBC padding oracle covers 3–4; when the target difficulty leaves the current template's band, the generator switches template.

## Security model

The repository contains **intentionally vulnerable code**, but only under `flagloop/generator/templates/` (and generated challenges under `challenges/`). The platform code is meant to be secure.

- **Container hardening:** `--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 --memory 256m --cpus 0.5 --user 1000:1000 --network ctf-internal`. Containers never get `--privileged`, host networking, the Docker socket or host mounts. Every container is started through one helper, `flagloop/validator/docker_run.py`.
- **EC2 host:** only ports 80/443 are open (no SSH; it is managed via SSM). IMDSv2 is required with hop limit 1, so containers can't reach instance credentials. The instance role has minimal rights.
- **Prompt injection:** writeups are wrapped as delimited data and never placed in the system prompt. The grader accepts only structured output and clamps scores to 0–4. A separate model screens writeups for injection first; a suspected writeup's score is withheld and excluded from all averages. A test corpus is in `tests/injection/`.
- **Portal:** Pydantic validation on all inputs, Jinja2 autoescape, rate-limited flag submission, MACs compared with `hmac.compare_digest`, login tokens stored only as SHA-256 hashes, and the task sheet rendered in a sandboxed frame with a strict CSP.
- **Secrets:** locally in `.env` (gitignored), in AWS in SSM Parameter Store. No flags or tokens go into logs.

## Repository layout

```
flagloop/
  schemas/        Pydantic contracts shared by all modules (challenge, jobs, grading, report)
  llm.py          single entry point for every Bedrock call: model choice, retries,
                  refusal fallback, structured output, logging
  models.toml     task → model mapping, max tokens, temperature
  generator/      prompts, templates (_base = fixed flag middleware), handout, similarity (V9)
  validator/      checks V1–V7, hardened docker_run helper, tool and solver images
  deployer/       container + Caddy route per challenge
  flagsvc/        flag minting service and launch tokens
  worker.py       EC2 job loop: validate, pass back, deploy, rehydrate, watchdog
  portal/         FastAPI app, DynamoDB repository, Jinja2 templates, static assets
  grader/         rubric grading, injection screen, daily report
  adapter/        rule-based recommendation + LLM rationale and teacher summary
  cli.py          local entry points used by the Makefile
frontend/         React source of the portal (bundled into flagloop/portal/static)
infra/            deploy.py (idempotent boto3 provisioning) and EC2 bootstrap/systemd units
tests/            unit tests (no network, Docker or LLM) and the prompt-injection corpus
```

## Getting started

Requirements: Python ≥ 3.14 with [uv](https://docs.astral.sh/uv/), and Docker for validation and deployment.

```bash
uv sync                 # create the venv and install dependencies
cp .env.example .env    # local settings and secrets
make test               # unit tests: no network, no Docker, no LLM
make portal             # demo portal on http://localhost:8000
```

The local portal uses an in-memory store with a demo challenge and simulated feedback, so it needs no AWS. Log in with `/login/demo-alice` (student) or `/login/demo-teacher` (tutor). Demo logins are refused when the portal runs in AWS.

### More targets

| Command | Purpose |
|---|---|
| `make setup` | venv, Docker network `ctf-internal`, build the flag service, solver and tool images |
| `make up` / `make down` | start / stop the flag service locally |
| `make generate CATEGORY=web` | generate one challenge (needs Bedrock access) |
| `make validate DIR=challenges/generated/<id>` | run the validator on a challenge (needs Docker) |
| `make deploy DIR=…` | deploy a challenge locally |
| `make day` | the full daily loop locally |
| `make grade DATE=YYYY-MM-DD` | grade writeups and build the daily report |
| `make test-llm` | live checks against Bedrock, such as the injection corpus |
| `make aws-deploy` | provision or update everything in AWS (`infra/deploy.py`) |
| `make help` | list all targets |

### Deploying to AWS

`infra/deploy.py` uses only boto3 (no CloudFormation) and is idempotent. Before the first run, store two random secrets as SSM SecureStrings: `/flagloop/flag_secret` and `/flagloop/launch_secret`. The script then creates or updates:

- the S3 bucket, the DynamoDB table and the SQS queues;
- the IAM roles;
- the four Lambdas and the portal's Function URL;
- the daily schedule;
- the Elastic IP, the security group and the EC2 host.

At the end it prints the portal URL and the challenge domain. Challenges are served at `http://<challenge-id>.<elastic-ip>.nip.io`. Region: `eu-central-1`.

## Tech stack

Python 3.14 · Pydantic v2 · FastAPI + Mangum · React · Jinja2 · Amazon Bedrock (Claude Haiku, Amazon Nova, Titan embeddings) · AWS Lambda, EC2, S3, DynamoDB, SQS, EventBridge Scheduler, SSM · Docker · Caddy · ffuf · sqlmap · pytest · uv

## Status and known limits

This is a hackathon prototype.

- **Two templates:** web SQL injection and a crypto CBC padding oracle. Difficulty 5 and static (file-based) challenges are not implemented yet.
- **No solve-time data yet.** The difficulty +1 rule needs solve times, which aren't measured yet, so in practice difficulty only goes down or stays the same.
- **"Fix" mode** (students patch the vulnerability) is planned but not built.
- **V6-L1 has blind spots:** sqlmap runs at level 1 and ffuf uses a short wordlist. The check fails open if the tool image is missing.
- **V8 isn't built:** an LLM solver agent that would measure the observed difficulty.
- **Shared containers:** all students of a challenge share one container.

## Team

Built at hackaTUM 2026 by a team of two humans, each working with an AI coding agent. The two tracks were generation/validation/deployment and portal/grading/adaptation. `AGENTS.md` contains the working rules the agents followed.
