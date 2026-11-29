"""Settings and secrets. Locally from env/.env, in AWS from SSM Parameter Store."""

import functools
import os

SSM_PREFIX = "/flagloop/"


@functools.cache
def secret(name: str) -> bytes:
    """`secret("flag_secret")` reads env FLAGLOOP_FLAG_SECRET, else SSM /flagloop/flag_secret."""
    value = os.environ.get(f"FLAGLOOP_{name.upper()}")
    if value is None:
        import boto3

        ssm = boto3.client("ssm")
        value = ssm.get_parameter(Name=SSM_PREFIX + name, WithDecryption=True)["Parameter"]["Value"]
    return value.encode()


def setting(name: str, default: str | None = None) -> str:
    value = os.environ.get(f"FLAGLOOP_{name.upper()}", default)
    if value is None:
        raise KeyError(f"missing setting FLAGLOOP_{name.upper()}")
    return value
