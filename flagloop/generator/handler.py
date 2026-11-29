"""Generator Lambda: thin wrapper around generate.generate()."""

import json
import os
import re
from datetime import date

from flagloop.config import setting
from flagloop.generator.generate import generate
from flagloop.schemas import Meta, Recommendation, ValidateJob
from flagloop.schemas.challenge import CHALLENGE_ID_PATTERN
from flagloop.storage import Store, default_store

REQUEST_KEYS = ("category", "recommendation", "rationale", "day")


def request_key(challenge_id: str) -> str:
    """The generation request, kept outside challenges/<id>/ so the worker can pass a failure back (§8)."""
    return f"requests/{challenge_id}.json"


def last_challenge_id(store: Store, event: dict) -> str | None:
    """The challenge the adapter reported on. A pass-back carries only the failed draft's id in
    `previous`, so the id comes from that draft's stored request (the worker forwards fixed keys)."""
    if event.get("last_challenge_id"):
        return event["last_challenge_id"]
    previous = event.get("previous")
    if previous and store.exists(request_key(previous)):
        return json.loads(store.read_text(request_key(previous))).get("last_challenge_id")
    return None


def previous_difficulty(store: Store, challenge_id: str | None) -> int | None:
    """meta.difficulty of the last challenge; None (→ base difficulty) if unknown or unreadable."""
    if not challenge_id or not re.fullmatch(CHALLENGE_ID_PATTERN, challenge_id):
        return None
    try:
        return Meta.model_validate_json(store.read_text(f"challenges/{challenge_id}/meta.json")).difficulty
    except (OSError, ValueError):
        return None


def enqueue_validation(challenge_id: str, attempt: int = 1) -> bool:
    """§5.1 step 3: hand the new challenge to the EC2 worker (V2-V8 need Docker)."""
    queue_url = os.environ.get("FLAGLOOP_QUEUE_URL")
    if not queue_url:
        return False
    import boto3

    sqs = boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
    sqs.send_message(QueueUrl=queue_url,
                     MessageBody=ValidateJob(challenge_id=challenge_id, attempt=attempt).model_dump_json())
    return True


def handler(event: dict, context: object) -> dict:
    """event: {"category", "recommendation", "rationale", "day", "last_challenge_id"} (the last key is
    optional: without it the difficulty starts from the base); a worker pass-back adds
    {"validation_attempt": 2|3, "errors": "<failed checks of the previous draft>", "previous": "<id>"}.

    generate() runs the V1 + V9 retry loop and the template fallback internally (§8). The new
    challenge goes to the worker via SQS; it reaches the portal only once Docker validation
    passes (worker publishes "awaiting_approval"), so failed drafts never show on the dashboard.
    """
    store = default_store()
    last_id = last_challenge_id(store, event)
    attempt = int(event.get("validation_attempt", 1))
    errors = event.get("errors")
    if errors:
        errors = f"Docker validation of your previous draft (attempt {attempt - 1} of 3) failed:\n{errors}"
    cid = generate(
        store,
        category=event["category"],
        rec=Recommendation.model_validate(event["recommendation"]),
        rationale=event["rationale"],
        day=event["day"],
        today=date.today(),
        challenge_domain=setting("challenge_domain", "localhost"),
        errors=errors,
        previous_difficulty=previous_difficulty(store, last_id),
    )
    request = {key: event[key] for key in REQUEST_KEYS} | {
        "validation_attempt": attempt, "previous": event.get("previous"), "last_challenge_id": last_id}
    store.write_text(request_key(cid), json.dumps(request))
    return {"challenge_id": cid, "validation_attempt": attempt, "validate_queued": enqueue_validation(cid, attempt)}
