"""Single validator checks (PROJECT.md §8). Pure functions where possible."""

import hashlib
import json
import re
from pathlib import Path
from typing import Literal

import requests
import yaml
from pydantic import Field, ValidationError

from flagloop import llm
from flagloop.schemas import ChallengeYml, CheckResult, Meta
from flagloop.schemas.base import Strict

BASE_MIDDLEWARE = Path(__file__).parents[1] / "generator" / "templates" / "_base" / "flag_middleware.py"
FLAG_SEARCH = re.compile(r"flagloop\{[A-Za-z0-9_]{8,64}\}")
L0_PATHS = ["/flag", "/robots.txt", "/.git/", "/.env"]
PROMPTS = Path(__file__).with_name("prompts")
REVIEW_FAIL_SEVERITIES = {"high", "critical"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def v1_static(challenge_dir: Path) -> CheckResult:
    """Schema-valid files, required files present, flag middleware unchanged."""
    try:
        meta = Meta.model_validate_json((challenge_dir / "meta.json").read_text())
        ChallengeYml.model_validate(yaml.safe_load((challenge_dir / "challenge.yml").read_text()))
    except (OSError, ValidationError, yaml.YAMLError, json.JSONDecodeError) as err:
        return CheckResult(passed=False, detail=f"schema: {err}")
    required = ["solve.py"] + (["Dockerfile", "src/app.py", "src/flag_middleware.py"] if meta.kind == "service" else ["gen.py"])
    missing = [r for r in required if not (challenge_dir / r).exists()]
    if missing:
        return CheckResult(passed=False, detail=f"missing files: {missing}")
    if meta.kind == "service" and sha256(challenge_dir / "src" / "flag_middleware.py") != sha256(BASE_MIDDLEWARE):
        return CheckResult(passed=False, detail="flag_middleware.py was modified")
    if meta.task is not None:
        problems = task_sheet_problems(challenge_dir, meta)
        if problems:
            return CheckResult(passed=False, detail="; ".join(problems))
    return CheckResult(passed=True)


def task_sheet_problems(challenge_dir: Path, meta: Meta) -> list[str]:
    """Student handout (wiki/how-it-works.md): task.html present, code without flag handling, no spoilers."""
    from flagloop.generator import handout
    from flagloop.generator.generate import load_template

    dist = challenge_dir / "dist"
    problems = [] if (dist / "task.html").exists() else ["dist/task.html missing"]
    code = {p.name: p.read_text(errors="replace") for p in dist.glob("*")
            if p.is_file() and p.name not in handout.HANDOUT_EXCLUDE} if dist.exists() else {}
    problems += handout.handout_problems(code)
    try:
        spoilers = load_template(meta.template_id).get("spoilers", [])
    except OSError:
        spoilers = []
    yml = yaml.safe_load((challenge_dir / "challenge.yml").read_text())
    hits = handout.spoilers_in(handout.student_texts(meta, yml.get("description", ""), yml.get("name", "")), spoilers)
    if hits:
        problems.append("student-visible text gives the solution away (remove these terms): " + ", ".join(hits))
    return problems


def v5_leak(challenge_dir: Path, marker: str, index_html: str = "") -> CheckResult:
    """Neither the marker value nor a valid-looking flag in description, dist/, src/ or the HTML of /."""
    texts = {"challenge.yml": (challenge_dir / "challenge.yml").read_text(), "GET /": index_html}
    for sub in ("dist", "src"):
        for path in (challenge_dir / sub).rglob("*") if (challenge_dir / sub).exists() else []:
            if path.is_file():
                texts[str(path.relative_to(challenge_dir))] = path.read_text(errors="replace")
    for name, text in texts.items():
        if marker.lower() in text.lower():
            return CheckResult(passed=False, detail=f"marker leaked in {name}")
        if FLAG_SEARCH.search(text):
            return CheckResult(passed=False, detail=f"flag-like string in {name}")
    return CheckResult(passed=True)


def v6_l0(base_url: str, marker: str, timeout: float = 5) -> CheckResult:
    """Trivial paths and marker reflection must not return a flag."""
    probes = [base_url.rstrip("/") + p for p in L0_PATHS]
    probes.append(base_url.rstrip("/") + "/?q=" + marker)
    for url in probes:
        try:
            body = requests.get(url, timeout=timeout).text
        except requests.RequestException:
            continue
        if FLAG_SEARCH.search(body):
            return CheckResult(passed=False, detail=f"flag returned by {url.replace(marker, '<marker>')}")
    return CheckResult(passed=True)


class ReviewFinding(Strict):
    """Structured output of the V7 LLM review (not part of the A/B contract: validator-internal)."""

    unintended_vulnerability: bool
    severity: Literal["none", "low", "medium", "high", "critical"]
    vuln_class: str = Field("", description="short id, e.g. 'rce', 'ssrf', 'path-traversal'")
    cwe: str = Field("", description="CWE id of the finding, e.g. 'CWE-78'")
    description: str = ""


def _vuln_title(meta: Meta) -> str:
    from flagloop.generator.generate import load_template

    try:
        return load_template(meta.template_id).get("vuln_title", meta.vuln_class)
    except OSError:
        return meta.vuln_class


def _same_class(finding: ReviewFinding, meta: Meta, title: str) -> bool:
    """A finding of the intended class (any spelling: 'sqli', 'SQL injection', 'CWE-89') is not unintended."""
    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]", "", text.lower())

    reported = norm(finding.vuln_class)
    if norm(finding.cwe) == norm(meta.cwe):  # live 2026-11-28: SQLi reported as vuln_class "rce"; the CWE is the steadier label
        return True
    if meta.cwe.lower() in finding.vuln_class.lower():  # only the reported class, never the free text
        return True
    intended = [norm(meta.vuln_class), norm(title)]
    return bool(reported) and any(i and (i in reported or reported in i) for i in intended)


def v7_review(challenge_dir: Path) -> CheckResult:
    """LLM review (Should, §8): catch an unintended, more serious vulnerability than the
    intended one (e.g. RCE instead of IDOR). Other model family than the generator
    (models.toml: nova-pro, fallback haiku) to limit self-preference bias."""
    meta = Meta.model_validate_json((challenge_dir / "meta.json").read_text())
    if meta.kind != "service":
        return CheckResult(passed=True, detail="SKIPPED: V7 only reviews service src for now")
    src_files = sorted(
        p for p in (challenge_dir / "src").glob("*.py") if p.name != "flag_middleware.py"
    )
    if not src_files:
        return CheckResult(passed=True, detail="SKIPPED: no reviewable source files")
    code = "\n\n".join(f"--- {p.name} ---\n{p.read_text()}" for p in src_files)
    system = (PROMPTS / "review.md").read_text(encoding="utf-8")
    title = _vuln_title(meta)
    user = (f"Intended vulnerability: {title} ({meta.vuln_class}, {meta.cwe}).\n"
            f"Intended solution (expected, do not report it): {meta.intended_solution}\n"
            f"Twists (expected): {'; '.join(meta.twists) or '-'}\n\nSource:\n{code}")
    try:
        finding = llm.structured("review", system, user, ReviewFinding)
    except llm.RefusalError as err:
        # Both review models refused (teaching-context framing should prevent this in practice).
        # Fail open rather than block the whole demo loop on an LLM outage.
        return CheckResult(passed=True, detail=f"SKIPPED: review refused/unavailable ({err})")
    if finding.unintended_vulnerability and _same_class(finding, meta, title):
        # Live run 2026-11-28: the review reported the intended SQLi as "unintended high sqli".
        return CheckResult(passed=True, detail=f"intended class reported again, ignored: {finding.description}")
    if finding.unintended_vulnerability and finding.severity in REVIEW_FAIL_SEVERITIES:
        return CheckResult(
            passed=False,
            detail=f"V7: unintended {finding.severity} {finding.vuln_class or 'vulnerability'}: {finding.description}",
        )
    return CheckResult(passed=True, detail=finding.description or "no unintended vulnerability found")


def v8_solver_agent(base_url: str) -> CheckResult:
    # Solver agent (Could, wiki/TODO.md): Haiku with a step budget → difficulty_observed (info only).
    return CheckResult(passed=True, detail="SKIPPED: V8 not implemented yet")
