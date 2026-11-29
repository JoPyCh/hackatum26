"""The only way to start containers (AGENTS.md security rules 2 + 3).

Untrusted containers (generated challenges, solver, L1 tools) get the hardened
flags, the internal network and no volumes. Trusted containers (our own images,
e.g. flagsvc with its count log) may additionally mount a volume.
"""

import re
import subprocess
from dataclasses import dataclass, field

NETWORK = "ctf-internal"
TRUSTED_PREFIX = "flagloop/"  # our own images: flagloop/flagsvc, flagloop/solver, flagloop/tools
HARDENED = [
    "--read-only", "--tmpfs", "/tmp",
    "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
    "--pids-limit", "128", "--memory", "256m", "--cpus", "0.5",
    "--user", "1000:1000",
]
_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")


class UnsafeContainerError(ValueError):
    pass


@dataclass
class ContainerSpec:
    image: str
    name: str
    env: dict[str, str] = field(default_factory=dict)
    command: list[str] = field(default_factory=list)
    network: str = NETWORK
    volumes: list[tuple[str, str]] = field(default_factory=list)  # (host path, container path)
    trusted: bool = False
    detach: bool = True  # False: run to completion (solver, tools), stdin allowed


def build_run_args(spec: ContainerSpec) -> list[str]:
    if spec.network != NETWORK:
        raise UnsafeContainerError(f"containers must use the {NETWORK} network")
    if spec.trusted and not spec.image.startswith(TRUSTED_PREFIX):
        raise UnsafeContainerError(f"only images under {TRUSTED_PREFIX} can be trusted")
    if spec.volumes and not spec.trusted:
        raise UnsafeContainerError("untrusted containers get no volumes")
    if not _NAME.match(spec.name):
        raise UnsafeContainerError(f"bad container name: {spec.name!r}")
    for host, _ in spec.volumes:
        if "docker.sock" in host:
            raise UnsafeContainerError("never mount the Docker socket")
    for key in spec.env:
        if not _ENV_KEY.match(key):
            raise UnsafeContainerError(f"bad env key: {key!r}")

    args = ["docker", "run", "--name", spec.name, "--label", "flagloop=1"]
    args += ["--detach"] if spec.detach else ["--rm", "--interactive"]
    args += HARDENED + ["--network", spec.network]
    for key, value in spec.env.items():
        args += ["--env", f"{key}={value}"]
    for host, container in spec.volumes:
        args += ["--volume", f"{host}:{container}"]
    return args + [spec.image] + spec.command


def run(spec: ContainerSpec, stdin: bytes | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
    """Start a container. For detach=False, `stdin` is piped in (e.g. solve.py via `python -`)."""
    if stdin is not None and spec.detach:
        raise UnsafeContainerError("stdin only for non-detached containers")
    return subprocess.run(build_run_args(spec), input=stdin, capture_output=True, timeout=timeout, check=False)


def stop(name: str) -> None:
    subprocess.run(["docker", "rm", "--force", name], capture_output=True, check=False)
