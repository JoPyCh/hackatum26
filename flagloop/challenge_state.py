"""Portal-facing challenge state written by track A (PROJECT.md §5.1 steps 3-6).

The generator, the validator and the deployer run on the track A side; the portal only shows
what is in DynamoDB. This module turns the canonical files in the store (challenge.yml,
meta.json) into the portal summary and moves the status along:

    generator → (worker) awaiting_approval → (portal) deploying → (worker) live | failed

A draft that fails validation is never written here: it exists only in S3 and the logs.

Without FLAGLOOP_TABLE (local CLI runs) nothing is written and the calls return False.
"""

import os

import yaml

from flagloop.portal.repo import Challenge, DynamoRepo
from flagloop.schemas import ChallengeYml, Meta
from flagloop.storage import Store


def portal_repo() -> DynamoRepo | None:
    return DynamoRepo.from_env() if os.environ.get("FLAGLOOP_TABLE") else None


def summary(store: Store, challenge_id: str, status: str) -> Challenge:
    yml = ChallengeYml.model_validate(yaml.safe_load(store.read_text(f"challenges/{challenge_id}/challenge.yml")))
    meta = Meta.model_validate_json(store.read_text(f"challenges/{challenge_id}/meta.json"))
    return Challenge(id=challenge_id, name=yml.name, description=yml.description,
                     connection_info=yml.connection_info or "", status=status,
                     hints=[hint.content for hint in yml.hints], rationale=meta.rationale, tier=meta.tier or "")


def publish(store: Store, challenge_id: str, status: str, repo=None) -> bool:
    """Create/update the portal summary with `status` (a ChallengeStatus value)."""
    repo = repo if repo is not None else portal_repo()
    if repo is None:
        return False
    repo.upsert_challenge(summary(store, challenge_id, status))
    return True


def mark_deployed(store: Store, challenge_id: str, connection_info: str) -> None:
    """After a successful deploy: challenge.yml state 'visible' + the URL it is really served at.

    The generator writes the URL for the domain it knew; challenges made locally (CLI) carry http://<id>.localhost. The deployer knows the real host, so it wins.
    """
    key = f"challenges/{challenge_id}/challenge.yml"
    yml = ChallengeYml.model_validate(yaml.safe_load(store.read_text(key)))
    if yml.state != "visible" or yml.connection_info != connection_info:
        yml = yml.model_copy(update={"state": "visible", "connection_info": connection_info})
        store.write_text(key, yaml.safe_dump(yml.model_dump(exclude_none=True), sort_keys=False))


def sync_flag_counts(summary_by_challenge: dict[str, dict[str, int]], repo=None) -> int:
    """flagsvc counts → DynamoDB (dashboard + daily report). Returns how many challenges were written."""
    repo = repo if repo is not None else portal_repo()
    if repo is None:
        return 0
    for challenge_id, counts in summary_by_challenge.items():
        repo.upsert_flag_counts(challenge_id, counts)
    return len(summary_by_challenge)
