"""Deploy a validated challenge on the EC2 (PROJECT.md §5.1 step 6, §7.2)."""

import secrets
import subprocess
import time
from pathlib import Path

import requests

from flagloop import config
from flagloop.flagsvc import flags
from flagloop.schemas import Meta
from flagloop.validator.docker_run import ContainerSpec, run, stop
from flagloop.validator.validate import CHALLENGE_PORT, container_ip

FLAGSVC_NAME = "flagsvc"
FLAGSVC_DATA = "/var/lib/flagloop"  # flags.jsonl, read by the worker
CADDY_ADMIN = "http://localhost:2019"


def ensure_flagsvc() -> None:
    """Start the production flagsvc once (trusted image, count log on a host volume)."""
    running = subprocess.run(["docker", "ps", "-q", "-f", f"name=^{FLAGSVC_NAME}$"], capture_output=True, text=True)
    if running.stdout.strip():
        return
    stop(FLAGSVC_NAME)
    run(ContainerSpec(
        image="flagloop/flagsvc", name=FLAGSVC_NAME, trusted=True, volumes=[(FLAGSVC_DATA, "/data")],
        env={"FLAGLOOP_FLAG_SECRET": config.secret("flag_secret").decode(),
             "FLAGLOOP_LAUNCH_SECRET": config.secret("launch_secret").decode()},
    ))


def challenge_host(challenge_id: str) -> str:
    """One subdomain per challenge (PROJECT.md §5): <challenge_id>.<FLAGLOOP_CHALLENGE_DOMAIN>."""
    return f"{challenge_id}.{config.setting('challenge_domain', 'localhost')}"


def add_caddy_route(challenge_id: str, upstream: str) -> None:
    """Route the challenge's subdomain to its container via Caddy's admin API."""
    route = {
        "@id": f"chal-{challenge_id}",
        "match": [{"host": [challenge_host(challenge_id)]}],
        "handle": [{"handler": "reverse_proxy", "upstreams": [{"dial": upstream}]}],
    }
    requests.delete(f"{CADDY_ADMIN}/id/chal-{challenge_id}", timeout=5)
    # PUT on index 0 inserts before the Caddyfile's catch-all route.
    requests.put(f"{CADDY_ADMIN}/config/apps/http/servers/srv0/routes/0", json=route, timeout=5).raise_for_status()


def remove_caddy_route(challenge_id: str) -> None:
    requests.delete(f"{CADDY_ADMIN}/id/chal-{challenge_id}", timeout=5)  # 404 if there is none: fine


def container_name(challenge_id: str) -> str:
    return f"chal-{challenge_id}"[:63]


def stop_challenge(challenge_id: str) -> None:
    """Tutor "stop": no route, no container. The files stay in the store; "start" deploys again."""
    remove_caddy_route(challenge_id)
    stop(container_name(challenge_id))


def container_healthy(name: str) -> bool:
    """GET /health answers 200 (every service template has the route)."""
    try:
        return requests.get(f"http://{container_ip(name)}:{CHALLENGE_PORT}/health", timeout=5).status_code == 200
    except (requests.RequestException, subprocess.CalledProcessError):
        return False


def wait_for_caddy(seconds: int = 60) -> bool:
    """The worker starts right after Caddy; its admin API may need a moment."""
    for _ in range(seconds):
        try:
            requests.get(f"{CADDY_ADMIN}/config/", timeout=2)
            return True
        except requests.RequestException:
            time.sleep(1)
    return False


def container_running(name: str) -> bool:
    out = subprocess.run(["docker", "ps", "-q", "-f", f"name=^{name}$"], capture_output=True, text=True)
    return bool(out.stdout.strip())


def restore(challenge_dir: Path) -> None:
    """Route a live challenge again after a restart; redeploy it if its container is gone."""
    meta = Meta.model_validate_json((challenge_dir / "meta.json").read_text())
    name = container_name(meta.id)
    if container_running(name) and container_running(FLAGSVC_NAME):
        add_caddy_route(meta.id, f"{container_ip(name)}:{CHALLENGE_PORT}")
    else:
        deploy(challenge_dir)


def deploy(challenge_dir: Path) -> None:
    meta = Meta.model_validate_json((challenge_dir / "meta.json").read_text())
    if meta.kind != "service":
        # Static challenges (gen.py with FLAG=flags.mint(secret, id, "static")) are not supported yet (wiki/TODO.md).
        raise NotImplementedError("static deploy")
    ensure_flagsvc()
    image = f"flagloop-chal/{meta.id}:live"
    subprocess.run(["docker", "build", "-q", "-t", image, "-f", str(challenge_dir / "Dockerfile"),
                    str(challenge_dir / "src")], check=True, timeout=180)
    name = container_name(meta.id)
    stop(name)
    run(ContainerSpec(image=image, name=name, env={
        "FLAG_MARKER": secrets.token_hex(16),  # fresh per deployment, never stored
        "CHALLENGE_ID": meta.id,
        "FLAGSVC_URL": f"http://{FLAGSVC_NAME}:8080",
        "FLAGSVC_KEY": flags.challenge_key(config.secret("flag_secret"), meta.id),  # only flags for this challenge
    }))
    add_caddy_route(meta.id, f"{container_ip(name)}:{CHALLENGE_PORT}")
    # Status "live" + challenge.yml state "visible" are published by the worker (worker.handle).
