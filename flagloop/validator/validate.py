"""Validate one challenge on the EC2 worker (PROJECT.md §8). Needs Docker; never run generated code elsewhere."""

import json
import secrets
import subprocess
import time
from pathlib import Path

import requests

from flagloop.flagsvc import flags
from flagloop.schemas import CheckResult, Meta, ValidationResult
from flagloop.validator import checks, tools
from flagloop.validator.docker_run import ContainerSpec, run, stop

CHALLENGE_PORT = 5000


def v4_detail(returncode: int, printed: str, stderr: str) -> str:
    """Why V4 failed, phrased for the generator's retry (an empty detail gives it nothing to fix)."""
    reason = (f"solve.py exited with code {returncode}" if returncode != 0
              else "solve.py ran, but its last output line is not a valid flag for this challenge")
    detail = f"{reason}. Last line printed: {printed[:200]!r}. Expected: the flag the app reveals via the intended exploit."
    if stderr.strip():
        detail += f"\nstderr (tail): {stderr[-1500:]}"
    return detail


def container_ip(name: str) -> str:
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", name],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def wait_healthy(url: str, seconds: int = 30) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if requests.get(url, timeout=2).status_code == 200:
                return True
        except requests.RequestException:
            pass
        time.sleep(1)
    return False


def validate(challenge_dir: Path, attempt: int) -> ValidationResult:
    results: dict[str, CheckResult] = {}

    def done() -> ValidationResult:
        result = ValidationResult(
            challenge_id=challenge_dir.name, attempt=attempt, passed=all(c.passed for c in results.values()),
            checks=results,
        )
        (challenge_dir / "validation.json").write_text(result.model_dump_json(indent=2))
        return result

    results["V1"] = checks.v1_static(challenge_dir)
    if not results["V1"].passed:
        return done()
    meta = Meta.model_validate_json((challenge_dir / "meta.json").read_text())
    if meta.kind != "service":
        results["V2"] = CheckResult(passed=False, detail="static challenges (gen.py) are not supported yet")
        return done()

    run_id = secrets.token_hex(4)
    flag_secret, launch_secret, marker = secrets.token_hex(16), secrets.token_hex(16), secrets.token_hex(16)
    image = f"flagloop-chal/{meta.id}:{attempt}"
    names = {"svc": f"flagsvc-{run_id}", "chal": f"chal-{run_id}"}

    build = subprocess.run(
        ["docker", "build", "-q", "-t", image, "-f", str(challenge_dir / "Dockerfile"), str(challenge_dir / "src")],
        capture_output=True, text=True, timeout=180,
    )
    results["V2"] = CheckResult(passed=build.returncode == 0, detail=build.stderr[-2000:])
    if not results["V2"].passed:
        return done()

    try:
        run(ContainerSpec(image="flagloop/flagsvc", name=names["svc"], trusted=True, env={
            "FLAGLOOP_FLAG_SECRET": flag_secret, "FLAGLOOP_LAUNCH_SECRET": launch_secret, "FLAGSVC_LOG": "/tmp/flags.jsonl",
        }))
        run(ContainerSpec(image=image, name=names["chal"], env={
            "FLAG_MARKER": marker, "CHALLENGE_ID": meta.id, "FLAGSVC_URL": f"http://{names['svc']}:8080",
            "FLAGSVC_KEY": flags.challenge_key(flag_secret.encode(), meta.id),
        }))
        base_url = f"http://{container_ip(names['chal'])}:{CHALLENGE_PORT}"
        results["V3"] = CheckResult(passed=wait_healthy(base_url + "/health"), detail=base_url)
        if not results["V3"].passed:
            return done()

        solve = run(
            ContainerSpec(image="flagloop/solver", name=f"solve-{run_id}", detach=False,
                          command=["python", "-", "--host", names["chal"], "--port", str(CHALLENGE_PORT)]),
            stdin=(challenge_dir / "solve.py").read_bytes(), timeout=60,
        )
        lines = solve.stdout.decode(errors="replace").strip().splitlines()
        printed = lines[-1] if lines else ""
        ok = solve.returncode == 0 and flags.verify(flag_secret.encode(), meta.id, printed) is not None
        results["V4"] = CheckResult(passed=ok, detail="" if ok else v4_detail(
            solve.returncode, printed, solve.stderr.decode(errors="replace")))

        index_html = requests.get(base_url + "/", timeout=5).text
        results["V5"] = checks.v5_leak(challenge_dir, marker, index_html)
        results["V6"] = checks.v6_l0(base_url, marker)
        if results["V6"].passed:
            results["V6"] = tools.v6_l1(challenge_dir, meta, names["chal"], CHALLENGE_PORT, base_url, run_id)
        results["V7"] = checks.v7_review(challenge_dir)
        results["V8"] = checks.v8_solver_agent(base_url)
    finally:
        for name in names.values():
            stop(name)
    return done()


if __name__ == "__main__":
    import sys

    print(json.dumps(validate(Path(sys.argv[1]), 1).model_dump(mode="json"), indent=2))
