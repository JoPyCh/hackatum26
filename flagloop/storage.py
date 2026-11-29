"""File storage: the repo locally, S3 in AWS. Same keys in both.

    FLAGLOOP_STORE=.                 # local (default): keys map into the repo
    FLAGLOOP_STORE=s3://bucket/pfx   # AWS

Local mapping keeps the documented paths: "challenges/<id>/…" → challenges/generated/<id>/…
"""

import os
from pathlib import Path
from typing import Protocol

LOCAL_ALIASES = {"challenges/": "challenges/generated/"}


class Store(Protocol):
    def read_text(self, key: str) -> str: ...
    def write_text(self, key: str, text: str) -> None: ...
    def exists(self, key: str) -> bool: ...
    def list(self, prefix: str) -> list[str]: ...


def _check_key(key: str) -> str:
    if key.startswith("/") or ".." in key.split("/"):
        raise ValueError(f"bad storage key: {key!r}")
    return key


class LocalStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        _check_key(key)
        for prefix, target in LOCAL_ALIASES.items():
            if key.startswith(prefix):
                key = target + key[len(prefix) :]
        return self.root / key

    def read_text(self, key: str) -> str:
        return self._path(key).read_text(encoding="utf-8")

    def write_text(self, key: str, text: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def exists(self, key: str) -> bool:
        return self._path(key).exists()

    def list(self, prefix: str) -> list[str]:
        base = self._path(prefix)
        if not base.exists():
            return []
        return sorted(prefix.rstrip("/") + "/" + str(p.relative_to(base)) for p in base.rglob("*") if p.is_file())


class S3Store:
    def __init__(self, bucket: str, prefix: str = "") -> None:
        import boto3

        self.bucket, self.prefix = bucket, prefix.strip("/")
        self.s3 = boto3.client("s3")

    def _key(self, key: str) -> str:
        _check_key(key)
        return f"{self.prefix}/{key}" if self.prefix else key

    def read_text(self, key: str) -> str:
        return self.s3.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read().decode()

    def write_text(self, key: str, text: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=self._key(key), Body=text.encode())

    def exists(self, key: str) -> bool:
        resp = self.s3.list_objects_v2(Bucket=self.bucket, Prefix=self._key(key), MaxKeys=1)
        return resp.get("KeyCount", 0) > 0

    def list(self, prefix: str) -> list[str]:
        keys: list[str] = []
        strip = len(self.prefix) + 1 if self.prefix else 0
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self._key(prefix)):
            keys += [obj["Key"][strip:] for obj in page.get("Contents", [])]
        return sorted(keys)


def default_store() -> Store:
    target = os.environ.get("FLAGLOOP_STORE", ".")
    if target.startswith("s3://"):
        bucket, _, prefix = target[5:].partition("/")
        return S3Store(bucket, prefix)
    return LocalStore(Path(target))
