## Slide 1: Similarity check (V9): no repeats for students

**Flow** (runs in the generator Lambda, before any Docker work)

```
draft ─▶ V1 static ─▶ ① fingerprint ─▶ ② text overlap ─▶ ③ LLM judge (borderline only)
                          │                  │                     │
                     same template      > 0.6: reject         repeat? reject : ok
                     + same twists      < 0.4: ok
                       → reject         0.4–0.6: ③
reject ─▶ regenerate with "too similar to <id>, change story, data, routes" (max 3 tries, then template fallback)
```

**Decisions**
- **Compare only what varies.** Challenges share a template skeleton on purpose, so we compare the story, the solution and the code diff against the template, not the whole code.
- **The same vuln class is allowed.** The adapter repeats classes on purpose so students can practise. Only the same template plus the same twists is a repeat.
- **Cheap first, LLM last.** Word 3-gram Jaccard decides the clear cases. The LLM only answers the grey zone: "Would a student experience this as a repeat?"
- **It fails open.** If the judge is down, the challenge still goes out. Missing the daily challenge would be worse than a near-repeat.
- **No embeddings (yet).** The account has no Bedrock embedding model. They're the planned upgrade.

**Costs**
- Fingerprint and Jaccard: ~0 (pure Python, milliseconds, no API call)
- Judge: Nova Lite, temperature 0, max 500 tokens, **~0.5–0.9 s per call**, only for borderline cases
- One rejection = one more generator draft (Haiku, ~17–20 s)

*Speaker note: today's logs show the judge working both ways. It rejected "same UNION SELECT on `q`, only cosmetic changes" and accepted "garden center, different injection path".*

---

## Slide 2: Difficulty check: is it too easy?

**Flow: the triviality ladder** (runs on the EC2 worker, in sandboxed containers)

```
V4 solve.py gets the flag ─▶ L0 fixed probes ─▶ L1 standard tools ─▶ L2 solver agent
                              /flag, /.git,       ffuf + sqlmap       Haiku with a
                              /.env, marker       against the app     step budget
                              → leak = reject     → unintended path   → difficulty_observed
                                                    = reject            (info only, planned)
fail ─▶ findings go back to the generator ─▶ regenerate
```

**Decisions**
- **Escalating levels.** Each level only catches what the cheaper one before it missed.
- **L1 depends on difficulty.** sqlmap solving the intended SQLi is fine at difficulty ≤ 2 (beginners learn the tools). At ≥ 3 it means the challenge is too easy, so it's rejected.
- **Tools only find what's unintended.** Paths no route declares, or SQLi in a parameter `solve.py` doesn't use, fail the challenge.
- **Everything runs sandboxed.** Read-only containers with no capabilities, on an internal network only. Never on the host, never in a Lambda.
- **It fails open.** A missing tool image or a timeout is reported as SKIPPED. A broken scanner must not block the daily loop.
- **L2 is a signal, not a gate.** If a small model solves the challenge in a few steps, that tells us its real difficulty. It feeds the dashboard and doesn't reject anything.

**Costs**
- L0: a few HTTP requests, seconds
- L1: no API cost, it runs on the EC2 we already have. Capped at **60 s (ffuf) + 240 s (sqlmap)**
- L2 (planned): Haiku, about one call per step × step budget, once per challenge per day

*Speaker note: L0 and L1 are live. L2 (V8) is designed but not built yet.*
