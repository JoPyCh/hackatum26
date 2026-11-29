"""Generated `docker run` arguments only; Docker is never invoked."""

import pytest

from flagloop.validator.docker_run import HARDENED, ContainerSpec, UnsafeContainerError, build_run_args


def test_untrusted_container_gets_hardened_flags():
    args = build_run_args(ContainerSpec(image="flagloop-chal/x:1", name="chal-x", env={"FLAG_MARKER": "m"}))
    joined = " ".join(args)
    assert " ".join(HARDENED) in joined
    assert "--network ctf-internal" in joined
    assert "--privileged" not in args and "--volume" not in args


def test_untrusted_container_cannot_mount_volumes():
    with pytest.raises(UnsafeContainerError):
        build_run_args(ContainerSpec(image="flagloop-chal/x:1", name="x", volumes=[("/tmp", "/data")]))


def test_only_own_images_can_be_trusted():
    with pytest.raises(UnsafeContainerError):
        build_run_args(ContainerSpec(image="evil/image", name="x", trusted=True))
    args = build_run_args(
        ContainerSpec(image="flagloop/flagsvc", name="flagsvc", trusted=True, volumes=[("/var/lib/flagloop", "/data")])
    )
    assert "--volume" in args and "--read-only" in args


@pytest.mark.parametrize("network", ["host", "bridge", "none"])
def test_other_networks_rejected(network):
    with pytest.raises(UnsafeContainerError):
        build_run_args(ContainerSpec(image="flagloop-chal/x:1", name="x", network=network))


def test_docker_socket_never_mounted():
    with pytest.raises(UnsafeContainerError):
        build_run_args(ContainerSpec(image="flagloop/flagsvc", name="x", trusted=True,
                                     volumes=[("/var/run/docker.sock", "/var/run/docker.sock")]))


def test_solver_runs_interactive_and_removed():
    args = build_run_args(ContainerSpec(image="flagloop/solver", name="solve-x", detach=False,
                                        command=["python", "-", "--host", "chal-x", "--port", "5000"]))
    assert "--rm" in args and "--interactive" in args and "--detach" not in args
