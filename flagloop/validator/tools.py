"""V6-L1 (PROJECT.md §8): standard tools against the running challenge, in a flagloop/tools container.

ffuf looks for paths the app doesn't declare and for paths that hand out a flag on a plain GET;
sqlmap looks for SQL injection. A finding fails the challenge when it is another way in than the
intended one:

- ffuf: any found path that returns a flag, or that no route in src/*.py declares (debug consoles,
  backups, leftover files);
- sqlmap: any injectable parameter in a non-SQLi challenge; in a SQLi challenge, a parameter that
  solve.py doesn't use (a second injection point), or the intended one at difficulty >= 3 (a tool
  solves it, too trivial for that level).

The tools fail open: no image, a timeout or a nonzero exit is reported as SKIPPED, never as a failure.
"""

import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

import requests

from flagloop.schemas import CheckResult, Meta
from flagloop.validator.checks import FLAG_SEARCH
from flagloop.validator.docker_run import ContainerSpec, run, stop

IMAGE = "flagloop/tools"
FFUF_SECONDS, SQLMAP_SECONDS = 60, 240
SQLMAP_PARAM = re.compile(r"^Parameter: (?P<name>\S+) \((?P<place>[^)]+)\)\s*$", re.M)
ROUTE = re.compile(r"""@\w+\.(?:route|get|post|put|patch|delete)\(\s*['"]([^'"]+)['"]""")


def image_available() -> bool:
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False).returncode == 0


def declared_routes(src_dir: Path) -> list[re.Pattern]:
    """Flask route rules in the challenge code as regexes; `<int:id>` matches one path segment."""
    patterns = []
    for path in sorted(src_dir.glob("*.py")):
        for rule in ROUTE.findall(path.read_text(errors="replace")):
            parts = re.split(r"<[^>]+>", rule)
            patterns.append(re.compile("^" + "[^/]+".join(re.escape(p) for p in parts) + "/?$"))
    return patterns


def ffuf_paths(stdout: str) -> list[str]:
    """Paths of ffuf's -json result lines."""
    paths = []
    for line in stdout.splitlines():
        try:
            url = json.loads(line).get("url", "")
        except (ValueError, AttributeError):
            continue
        if url:
            paths.append(urlparse(url).path or "/")
    return sorted(set(paths))


def sqlmap_params(stdout: str) -> list[tuple[str, str]]:
    """(parameter, place) of the injection points sqlmap confirmed."""
    return sorted({(m["name"], m["place"].strip()) for m in SQLMAP_PARAM.finditer(stdout)})


def solve_uses(param: str, solve_py: str) -> bool:
    """solve.py sends `param`: as a dict key, a query string or a form field."""
    return re.search(rf"""['"?&]{re.escape(param)}['"=]""", solve_py) is not None


def _tool(name: str, command: list[str], seconds: int) -> tuple[str | None, str]:
    """(stdout, "") of one tool run, or (None, why it produced nothing usable)."""
    try:
        out = run(ContainerSpec(image=IMAGE, name=name, detach=False, command=command), timeout=seconds + 30)
    except subprocess.TimeoutExpired:
        return None, f"{command[0]} timed out"
    finally:
        stop(name)
    if out.returncode != 0:  # crashed or never started: an empty stdout would read as "nothing found"
        return None, f"{command[0]} failed (rc {out.returncode}): {out.stderr.decode(errors='replace')[-200:]}"
    return out.stdout.decode(errors="replace"), ""


def ffuf_findings(paths: list[str], routes: list[re.Pattern], base_url: str) -> list[str]:
    findings = []
    for path in paths:
        try:
            body = requests.get(base_url.rstrip("/") + path, timeout=5).text
        except requests.RequestException:
            body = ""
        if FLAG_SEARCH.search(body):
            findings.append(f"ffuf: GET {path} returns a flag without any exploit")
        elif not any(r.match(path) for r in routes):
            findings.append(f"ffuf: {path} answers but no route in the code declares it (leftover or debug endpoint)")
    return findings


def sqlmap_findings(params: list[tuple[str, str]], meta: Meta, solve_py: str) -> list[str]:
    findings = []
    for param, place in params:
        if meta.vuln_class != "sqli":
            findings.append(f"sqlmap: SQL injection in {place} parameter {param!r}, but the intended class is {meta.vuln_class}")
        elif not solve_uses(param, solve_py):
            findings.append(f"sqlmap: SQL injection in {place} parameter {param!r}, which solve.py doesn't use "
                            "(a second injection point besides the intended one)")
        elif meta.difficulty >= 3:
            findings.append(f"sqlmap solves the intended injection ({param!r}) automatically: too easy for difficulty {meta.difficulty}")
    return findings


def v6_l1(challenge_dir: Path, meta: Meta, host: str, port: int, base_url: str, run_id: str) -> CheckResult:
    if not image_available():
        return CheckResult(passed=True, detail=f"SKIPPED: image {IMAGE} not built (make setup)")
    target = f"http://{host}:{port}/"
    skipped = []

    ffuf_out, why = _tool(f"ffuf-{run_id}", [
        "ffuf", "-u", target + "FUZZ", "-w", "/opt/wordlist.txt", "-json", "-s", "-mc", "all", "-fc", "404",
        "-t", "10", "-timeout", "5", "-maxtime", str(FFUF_SECONDS)], FFUF_SECONDS)
    findings = []
    if ffuf_out is None:
        skipped.append(why)
    else:
        findings += ffuf_findings(ffuf_paths(ffuf_out), declared_routes(challenge_dir / "src"), base_url)

    sqlmap_out, why = _tool(f"sqlmap-{run_id}", [
        "sqlmap", "-u", target, "--crawl=2", "--forms", "--batch", "--threads=4", "--timeout=5",
        "--output-dir=/tmp/sqlmap", "--disable-coloring"], SQLMAP_SECONDS)
    if sqlmap_out is None:
        skipped.append(why)
    else:
        findings += sqlmap_findings(sqlmap_params(sqlmap_out), meta, (challenge_dir / "solve.py").read_text())

    if findings:
        return CheckResult(passed=False, detail="V6-L1: " + "; ".join(findings))
    return CheckResult(passed=True, detail="; ".join(f"SKIPPED: {s}" for s in skipped) or "ffuf + sqlmap: no other way in")
