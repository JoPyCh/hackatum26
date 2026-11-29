# flagloop

Daily AI-generated CTF challenges with a writeup feedback loop (hackaTUM 2026).

> The jury README comes Sunday morning. Until then this is the developer quickstart.

- Wiki index (start here): [wiki/README.md](wiki/README.md)
- Plan, architecture, contracts: [wiki/PROJECT.md](wiki/PROJECT.md)
- How the running system works: [wiki/how-it-works.md](wiki/how-it-works.md) · Deploy, test, debug: [wiki/operations.md](wiki/operations.md)
- Open work: [wiki/TODO.md](wiki/TODO.md)
- Rules for coding agents: [AGENTS.md](AGENTS.md)

## Quickstart

```bash
uv sync                 # Python 3.14 + dependencies
cp .env.example .env    # local secrets and settings
make test               # all tests
make portal             # portal on http://localhost:8000 (demo login: /login/demo-alice)
```

See `make help` for all targets.

Local demo portal, AWS deploy, login links, the browser test guide and debugging: [wiki/operations.md](wiki/operations.md).
