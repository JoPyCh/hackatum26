"""One-time operator tool to seed portal login links for an already-live challenge.

Run with ``uv run python -m flagloop.portal.seed --challenge-id <id>`` after setting
FLAGLOOP_TABLE, FLAGLOOP_STORE, and FLAGLOOP_CHALLENGE_DOMAIN. Login tokens are
printed once to stdout; do not save that output in the repository or a build log.
"""

import argparse
import json
import secrets
import sys

import yaml

from flagloop.portal.repo import Challenge, DynamoRepo, User
from flagloop.schemas import ChallengeYml, Meta
from flagloop.storage import default_store


def seed_live_challenge(challenge_id: str) -> list[dict[str, str]]:
    store = default_store()
    meta = Meta.model_validate_json(store.read_text(f"challenges/{challenge_id}/meta.json"))
    raw_challenge = yaml.safe_load(store.read_text(f"challenges/{challenge_id}/challenge.yml"))
    challenge_file = ChallengeYml.model_validate(raw_challenge)
    if meta.id != challenge_id:
        raise ValueError("challenge_id does not match the stored challenge metadata")
    if challenge_file.state != "visible" or not challenge_file.connection_info:
        raise ValueError("only a visible challenge with connection_info can be seeded as live")

    repo = DynamoRepo.from_env()
    repo.upsert_challenge(Challenge(
        id=challenge_id,
        name=challenge_file.name,
        description=challenge_file.description,
        connection_info=challenge_file.connection_info,
        status="live",
        hints=[hint.content for hint in challenge_file.hints],
        rationale=meta.rationale,
        tier=meta.tier or "",
    ))

    login_links = []
    for user in (
        # user_ref must match flagsvc's USER_ACTOR_RE (u + 1-11 alphanumerics): it is signed into launch tokens
        User("ualice", "Alice", "student"),
        User("ubob", "Bob", "student"),
        User("uteacher", "Teacher", "teacher"),
    ):
        token = secrets.token_urlsafe(32)
        repo.upsert_user(token, user)
        login_links.append({"user": user.name, "role": user.role, "token": token})
    return login_links


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--challenge-id", required=True)
    args = parser.parse_args()
    try:
        # Deliberately print tokens only to the operator's terminal, never to logs or files.
        print(json.dumps(seed_live_challenge(args.challenge_id), indent=2))
        return 0
    except (KeyError, ValueError, yaml.YAMLError) as error:
        print(f"Cannot seed portal profiles: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
