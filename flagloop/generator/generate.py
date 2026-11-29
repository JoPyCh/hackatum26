"""Generate one challenge (PROJECT.md §5, §7.1). Called by the generator Lambda and the CLI.

Steps: pick template → LLM draft → write challenge dir → V1 + V9 → enqueue validate job.
"""

import json
import secrets
import tomllib
from datetime import date, datetime, timezone
from pathlib import Path

import yaml
from pydantic import Field

from flagloop import llm
from flagloop.generator import handout
from flagloop.schemas import CheckResult, ChallengeYml, ExampleTable, Meta, Recommendation, TaskSheet, ValidationResult
from flagloop.schemas.base import Strict
from flagloop.schemas.challenge import Hint, RegexFlag
from flagloop.storage import Store

TEMPLATES = Path(__file__).with_name("templates")
PROMPTS = Path(__file__).with_name("prompts")
MIDDLEWARE = TEMPLATES / "_base" / "flag_middleware.py"


class DraftFile(Strict):
    path: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")  # file name inside src/
    content: str


class ChallengeDraft(Strict):
    """What the generator LLM returns. Ids, dates, flags and fixed files are set here, not by the LLM."""

    slug: str = Field(pattern=r"^[a-z0-9-]{3,40}$")
    name: str
    scenario: str  # the story, without naming the vulnerability or the twist
    goal: str  # what to find, e.g. "Read the gardener's storage memo."
    buzzwords: list[str] = Field(default=[], max_length=6)  # research starting points, never solution steps
    flag_location: str = ""  # one sentence: where the flag is stored
    example_tables: list[ExampleTable] = Field(default=[], max_length=3)  # flag cell = "flagloop{…}"
    hints: list[Hint] = []
    key_lines: list[str] = Field(default=[], max_length=6)  # lines of app.py the exploit depends on (last hint)
    learning_objectives: list[str] = Field(min_length=1, max_length=4)
    intended_solution: str
    twists: list[str] = []
    est_minutes: int = Field(ge=10, le=60)
    files: list[DraftFile]  # only files listed in template.toml llm_editable
    solve_py: str


def load_template(template_id: str) -> dict:
    with (TEMPLATES / template_id / "template.toml").open("rb") as f:
        return tomllib.load(f)


def all_templates() -> list[str]:
    return [path.name for path in sorted(TEMPLATES.iterdir())
            if not path.name.startswith("_") and (path / "template.toml").exists()]


def templates_in(category: str) -> list[str]:
    return [template_id for template_id in all_templates() if load_template(template_id)["category"] == category]


def band(template: dict) -> tuple[int, int]:
    lo, hi = template.get("difficulty", [1, 5])  # a template only supports its declared band (§8)
    return lo, hi


def pick_template(category: str, vuln_class: str) -> str:
    """Exact vuln-class match if one exists, else the first template of the category.

    An empty vuln_class (day 1, no history) means "any template of the category". The caller
    notes a substitution for a requested class in the rationale. Raises only when the category has no templates at all.
    """
    in_category = templates_in(category)
    for template_id in in_category:
        if load_template(template_id)["vuln_class"] == vuln_class:
            return template_id
    if in_category:
        return in_category[0]
    raise LookupError(f"no template for category {category!r}")


TOPIC_SWITCH_NOTE = {
    1: "This challenge moves on to a harder topic: the previous one has no harder level yet.",
    -1: "This challenge moves to a gentler topic: the previous one has no easier level.",
}


def choose(category: str, rec: Recommendation, previous_difficulty: int | None,
           base_difficulty: int = 2) -> tuple[str, int, bool]:
    """Template, difficulty and whether the topic switched, for the next challenge (§10 difficulty ladder).

    With the previous challenge's difficulty, the target is previous + delta. The recommended
    class's template keeps it if its band covers the target; otherwise the next challenge moves to a
    template (any category, same category first) whose band does, e.g. SQLi at 2 +1 → padding
    oracle at 3. At the ends of the ladder the difficulty is clamped. Without a previous difficulty
    (day 1, CLI) the target is base + delta, clamped to the recommended template's band.
    """
    template_id = pick_template(category, rec.vuln_class)
    lo, hi = band(load_template(template_id))
    if previous_difficulty is None:
        return template_id, max(lo, min(hi, base_difficulty + rec.difficulty_delta)), False
    target = max(1, min(5, previous_difficulty + rec.difficulty_delta))
    if lo <= target <= hi or rec.difficulty_delta == 0:
        return template_id, max(lo, min(hi, target)), False
    covering = [t for t in all_templates() if band(load_template(t))[0] <= target <= band(load_template(t))[1]]
    covering.sort(key=lambda t: load_template(t)["category"] != category)  # stable: same category first
    if covering:
        return covering[0], target, True
    return template_id, max(lo, min(hi, target)), False


MAX_USED_TWISTS = 6


def used_twists(template: dict, previous: list[tuple[Meta, str]]) -> list[str]:
    """Twists of earlier challenges of this template, newest first (only where the twist may vary)."""
    if not template.get("vary_twist"):
        return []
    mine = sorted((m for m, _ in previous if m.template_id == template["id"]),
                  key=lambda m: m.generation.created_at, reverse=True)
    return list(dict.fromkeys(t for m in mine for t in m.twists))[:MAX_USED_TWISTS]


def build_prompt(template: dict, rec: Recommendation, difficulty: int, errors: str | None,
                 used: list[str] | None = None) -> str:
    tdir = TEMPLATES / template["id"]
    files = "\n\n".join(f"--- {name} ---\n{(tdir / name).read_text()}" for name in template["llm_editable"])
    parts = [
        f"Template: {template['id']} ({template['vuln_class']}, {template['cwe']})",
        f"Target difficulty: {difficulty} (1-5), tier: {handout.tier_for(template, difficulty)}. "
        f"Mode: {rec.next_mode}. Focus: {', '.join(rec.focus) or '-'}.",
        "Forbidden in every student-visible text (name, scenario, goal, buzzwords, flag_location, example_tables): "
        + ", ".join(repr(term) for term in template.get("spoilers", [])),
        f"Free hint (cost 0): {'yes' if rec.free_hint else 'no'}. Notes: {rec.notes or '-'}",
        f"Editable files:\n{files}",
        f"Reference solve.py:\n{(tdir / 'solve.py').read_text()}",
    ]
    if template.get("generation_notes"):
        parts.append(f"Template-specific requirements:\n{template['generation_notes'].strip()}")
    if used:
        parts.append("Twists of earlier challenges. Do not reuse them, not even reworded or with another keyword; "
                     "build a different weakness in the input handling that your solve_py still gets past:\n- "
                     + "\n- ".join(used))
    if errors:
        parts.append(f"Your previous attempt failed validation:\n{errors}\nFix exactly these problems.")
    return "\n\n".join(parts)


def new_challenge_id(today: date, slug: str) -> str:
    """<date>-<slug>-<4 hex>. The suffix keeps parallel generations apart: drafts of one template tend to
    pick the same slug (live run 2026-11-28: two Lambdas wrote into one challenge dir). Max. 56 chars,
    so <id>.<domain> stays one DNS label."""
    return f"{today.isoformat()}-{slug}-{secrets.token_hex(2)}"


def task_sheet(draft: ChallengeDraft) -> TaskSheet:
    return TaskSheet(scenario=draft.scenario, goal=draft.goal, buzzwords=draft.buzzwords,
                     flag_location=draft.flag_location, example_tables=draft.example_tables)


def draft_key_lines(template: dict, draft: ChallengeDraft) -> tuple[list[tuple[int, str]], list[str]]:
    """The essential lines as students see them, and the LLM's lines that are not in the handout."""
    code = next((handout.sanitize_source(f.content) for f in draft.files if f.path == "app.py"), "")
    return handout.essential_lines(code, draft.key_lines, template.get("key_patterns", []))


def write_challenge(store: Store, template: dict, draft: ChallengeDraft, meta: Meta, connection_info: str) -> None:
    cid, tdir = meta.id, TEMPLATES / template["id"]
    allowed = set(template["llm_editable"])
    vuln_title = template.get("vuln_title", template["vuln_class"])
    yml = ChallengeYml(
        name=draft.name, author="flagloop", category=meta.category, description=handout.describe(meta, vuln_title),
        value=100, type="standard", connection_info=connection_info,
        flags=[RegexFlag(type="regex", content=r"flagloop\{[A-Za-z0-9_]{8,64}\}")],
        tags=[meta.vuln_class, f"difficulty-{meta.difficulty}"],
        hints=hints_for(template, draft, meta), state="hidden", version="0.1",
    )
    store.write_text(f"challenges/{cid}/challenge.yml", yaml.safe_dump(yml.model_dump(exclude_none=True), sort_keys=False))
    store.write_text(f"challenges/{cid}/meta.json", meta.model_dump_json(indent=2))
    store.write_text(f"challenges/{cid}/solve.py", draft.solve_py)
    for f in draft.files:
        if f.path not in allowed:
            raise ValueError(f"LLM tried to write a non-editable file: {f.path}")
        store.write_text(f"challenges/{cid}/src/{f.path}", f.content)
    for name in template["fixed"]:
        target = "Dockerfile" if name == "Dockerfile" else f"src/{name}"
        store.write_text(f"challenges/{cid}/{target}", (tdir / name).read_text())
    store.write_text(f"challenges/{cid}/src/flag_middleware.py", MIDDLEWARE.read_text())
    code_files: dict[str, str] = {}
    if template["kind"] == "service":
        # Code handout (wiki/how-it-works.md): app source without flag handling, comments, docstrings.
        code_files = {f.path: handout.sanitize_source(f.content) for f in draft.files if f.path.endswith(".py")}
        code_files["requirements.txt"] = (tdir / "requirements.txt").read_text()
    for name, text in code_files.items():
        store.write_text(f"challenges/{cid}/dist/{name}", text)
    store.write_text(f"challenges/{cid}/dist/task.html",
                     handout.render_task_html(meta, draft.name, vuln_title, code_files))


def hints_for(template: dict, draft: ChallengeDraft, meta: Meta) -> list[Hint]:
    """The LLM's nudges (not on the hard tier), then on every tier the essential lines as the last hint."""
    hints = list(draft.hints) if handout.shows(meta.tier, "hints") else []
    found = draft_key_lines(template, draft)[0] if template["kind"] == "service" else []
    if found:
        hints.append(Hint(content=handout.line_hint(found), cost=0))
    return hints


MAX_ATTEMPTS = 3


def challenge_text(store: Store, cid: str, meta: Meta, template: dict) -> str:
    """The variable parts V9 compares (§8): intended solution, twists and the lines of the
    editable source that differ from the template (not the shared skeleton)."""
    tdir = TEMPLATES / template["id"]
    diff_lines: list[str] = []
    for name in template["llm_editable"]:
        base = set((tdir / name).read_text().splitlines())
        current = store.read_text(f"challenges/{cid}/src/{name}").splitlines()
        diff_lines += [line for line in current if line.strip() and line not in base]
    return "\n".join([meta.intended_solution, *meta.twists, *diff_lines])


def mark_rejected(store: Store, cid: str, attempt: int, check: str, detail: str) -> None:
    """A draft rejected inside the generator gets a failed validation.json: visible as such in the store,
    and never a V9 reference for later drafts (students never saw it)."""
    result = ValidationResult(challenge_id=cid, attempt=attempt, passed=False,
                              checks={check: CheckResult(passed=False, detail=detail)})
    store.write_text(f"challenges/{cid}/validation.json", result.model_dump_json(indent=2))


def failed_validation(store: Store, cid: str) -> bool:
    key = f"challenges/{cid}/validation.json"
    try:
        return store.exists(key) and json.loads(store.read_text(key)).get("passed") is False
    except (OSError, ValueError):
        return False


def load_previous(store: Store, exclude: set[str]) -> list[tuple[Meta, str]]:
    """(meta, text) of the challenges students could have seen, for the V9 window check.

    Skips `exclude` (this call's own attempts: every attempt has its own id) and drafts that failed
    the Docker validation: a retry may keep its twists when it only fixes what failed.
    """
    out: list[tuple[Meta, str]] = []
    for key in store.list("challenges/"):
        if not key.endswith("/meta.json") or key.split("/")[1] in exclude or failed_validation(store, key.split("/")[1]):
            continue
        try:
            meta = Meta.model_validate_json(store.read_text(key))
            out.append((meta, challenge_text(store, meta.id, meta, load_template(meta.template_id))))
        except (OSError, LookupError, ValueError):
            continue  # skip unreadable/old challenges rather than fail generation
    return out


def _draft_once(
    store: Store, template: dict, rec: Recommendation, difficulty: int, rationale: str,
    day: int, today: date, attempt: int, errors: str | None, challenge_domain: str, used: list[str] | None = None,
) -> tuple[str, Meta, ChallengeDraft]:
    system = (PROMPTS / "generate.md").read_text(encoding="utf-8")
    prompt = build_prompt(template, rec, difficulty, errors, used)
    draft = llm.structured("generator", system, prompt, ChallengeDraft)
    cid = new_challenge_id(today, draft.slug)
    meta = Meta(
        id=cid, day=day, date=today, mode=rec.next_mode, category=template["category"], kind=template["kind"],
        template_id=template["id"], vuln_class=template["vuln_class"], cwe=template["cwe"], difficulty=difficulty,
        est_minutes=draft.est_minutes, learning_objectives=draft.learning_objectives, rationale=rationale,
        intended_solution=draft.intended_solution, twists=draft.twists,
        generation={"model": llm.resolve("generator").model_id, "attempts": attempt,
                    "created_at": datetime.now(timezone.utc)},
        tier=handout.tier_for(template, difficulty), task=task_sheet(draft),
    )
    write_challenge(store, template, draft, meta, f"http://{cid}.{challenge_domain}")  # subdomain per challenge
    return cid, meta, draft


def generate(
    store: Store, category: str, rec: Recommendation, rationale: str, day: int, today: date,
    base_difficulty: int = 2, challenge_domain: str = "localhost", max_attempts: int = MAX_ATTEMPTS,
    errors: str | None = None, previous_difficulty: int | None = None,
) -> str:
    """Draft with the LLM, run the in-Lambda checks V1 + V9, retry with the error on failure,
    and fall back to the template's deterministic variant after `max_attempts` (PROJECT.md §8).

    V2-V8 (Docker) run later on the worker; the caller enqueues a ValidateJob (SQS) for the EC2.
    """
    from flagloop.generator import similarity
    from flagloop.validator import checks
    from flagloop.worker import materialize

    template_id, difficulty, switched = choose(category, rec, previous_difficulty, base_difficulty)
    template = load_template(template_id)
    if switched:  # no class name: the tier may hide it from students (handout.shows)
        rationale = f"{rationale} {TOPIC_SWITCH_NOTE[rec.difficulty_delta]}"
    elif rec.vuln_class and template["vuln_class"] != rec.vuln_class:  # substitute → say so in the rationale (transparency, §3)
        rationale = f"{rationale} [no template for '{rec.vuln_class}' yet; used '{template['vuln_class']}']"
    if rec.next_mode not in template.get("modes", ["break"]):  # fix-it (§4 Should) not implemented yet
        rationale = f"{rationale} [{rec.next_mode} mode not supported by this template yet; generated a break challenge]"
        rec = rec.model_copy(update={"next_mode": "break"})
    # `errors` from the caller: the worker passes back a failed Docker validation (V2-V8) of the previous draft.

    own_attempts: set[str] = set()
    vectors: dict[str, list[float]] = {}
    used = used_twists(template, load_previous(store, exclude=own_attempts))
    for attempt in range(1, max_attempts + 1):
        cid, meta, draft = _draft_once(store, template, rec, difficulty, rationale, day, today, attempt, errors,
                                       challenge_domain, used)
        own_attempts.add(cid)
        local = materialize(store, cid)  # store-agnostic: run V1 on a materialized copy
        v1 = checks.v1_static(local)
        if not v1.passed:
            errors = f"V1 (static checks) failed: {v1.detail}"
            mark_rejected(store, cid, attempt, "V1", v1.detail)
            continue
        missing = draft_key_lines(template, draft)[1]
        wanted = [line for snippet in draft.key_lines for line in snippet.splitlines() if line.strip()]
        # Not on the last attempt either: the template's patterns still find the vulnerable line.
        if missing and len(missing) == len(wanted) and attempt < max_attempts:
            errors = f"key_lines: none of them is a line of your app.py. Copy each one exactly. Got: {missing[:3]}"
            mark_rejected(store, cid, attempt, "V1", errors)
            continue
        text, previous = challenge_text(store, cid, meta, template), load_previous(store, exclude=own_attempts)
        sim = similarity.judge(similarity.check(meta, text, previous), text, previous)
        # Not on the last attempt: a near-repeat is still better than the fixed template fallback.
        if sim.verdict != "too_similar" and attempt < max_attempts:
            limit = template.get("max_similarity", similarity.MAX_COSINE)
            sim = similarity.semantic(meta, text, previous, limit, vectors)
        if sim.verdict == "too_similar":
            theirs = next((m.twists for m, _ in previous if m.id == sim.other_id), [])
            errors = (f"V9: too similar to {sim.other_id} ({sim.reason}, score {sim.score}). "
                      f"Its twist was: {'; '.join(theirs) or '-'}. Use a clearly different twist where the template "
                      "allows it, and change the story, data and route/field names substantially.")
            mark_rejected(store, cid, attempt, "V9", errors)
            continue
        return cid

    return materialize_from_template(
        store, template["id"], today, day,
        rationale=f"{rationale} [template fallback after {max_attempts} failed generator attempts]",
        challenge_domain=challenge_domain, difficulty=difficulty,
    )


def materialize_from_template(
    store: Store, template_id: str, today: date, day: int = 1,
    rationale: str = "Template fallback (no LLM).", challenge_domain: str = "localhost",
    difficulty: int | None = None,
) -> str:
    """Write a challenge directory straight from a template's [fallback] block, no LLM.

    This is the deterministic fallback of PROJECT.md §8 and the way to validate a template
    on its own. app.py (llm_editable) and solve.py are taken verbatim from the template.
    """
    template = load_template(template_id)
    fb = template["fallback"]
    difficulty = fb["difficulty"] if difficulty is None else difficulty  # the generator's target, else the template's
    tdir = TEMPLATES / template_id
    draft = ChallengeDraft(
        slug=fb["slug"], name=fb["name"], scenario=fb["scenario"], goal=fb["goal"],
        buzzwords=fb.get("buzzwords", []), flag_location=fb.get("flag_location", ""),
        example_tables=[ExampleTable.model_validate(t) for t in fb.get("example_tables", [])],
        hints=[Hint.model_validate(h) for h in fb.get("hints", [])], key_lines=fb.get("key_lines", []),
        learning_objectives=fb["learning_objectives"], intended_solution=fb["intended_solution"],
        twists=fb.get("twists", []), est_minutes=fb["est_minutes"],
        files=[DraftFile(path=name, content=(tdir / name).read_text()) for name in template["llm_editable"]],
        solve_py=(tdir / "solve.py").read_text(),
    )
    cid = new_challenge_id(today, draft.slug)
    meta = Meta(
        id=cid, day=day, date=today, mode="break", category=template["category"], kind=template["kind"],
        template_id=template_id, vuln_class=template["vuln_class"], cwe=template["cwe"], difficulty=difficulty,
        est_minutes=draft.est_minutes, learning_objectives=draft.learning_objectives, rationale=rationale,
        intended_solution=draft.intended_solution, twists=draft.twists,
        generation={"model": "template-fallback", "attempts": 1, "created_at": datetime.now(timezone.utc)},
        tier=handout.tier_for(template, difficulty), task=task_sheet(draft),
    )
    write_challenge(store, template, draft, meta, f"http://{cid}.{challenge_domain}")
    return cid


def errors_from_validation(validation_json: str) -> str:
    data = json.loads(validation_json)
    return "\n".join(f"{k}: {v['detail']}" for k, v in data["checks"].items() if not v["passed"])
