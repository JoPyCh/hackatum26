"""EC2 worker (PROJECT.md §5.1 steps 4 + 6): SQS jobs → validator/deployer, flag counts → DynamoDB."""

import json
import os
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

from flagloop import challenge_state
from flagloop.flagsvc import counts
from flagloop.schemas import ControlJob, DeployJob, ValidateJob, parse_job
from flagloop.storage import Store, default_store

WORK_DIR = Path(os.environ.get("FLAGLOOP_WORK_DIR", "/tmp/flagloop"))
FLAG_LOG = Path("/var/lib/flagloop/flags.jsonl")
SYNC_EVERY_S = 60
MAX_ATTEMPTS = 3  # validation attempts per generation request: the first draft + 2 pass-backs (§8)
WATCH_EVERY_S = 60  # watchdog: restart crashed challenge containers
HEALTH_STRIKES = 2  # failed health checks in a row before a running container is replaced
MAX_RESTARTS, RESTART_WINDOW_S = 3, 600  # a crash loop must not keep the worker busy


def materialize(store: Store, challenge_id: str) -> Path:
    """Copy challenges/<id>/ from the store to a local dir for Docker."""
    target = WORK_DIR / challenge_id
    for key in store.list(f"challenges/{challenge_id}/"):
        path = target / key.removeprefix(f"challenges/{challenge_id}/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(store.read_text(key))
    return target


def handle(job: ValidateJob | DeployJob | ControlJob, store: Store, repo=None) -> str:
    """Run one job and publish the resulting status for the portal. Never raises: a failing job
    ends as status "failed" instead of killing the worker loop (and SQS redelivering it 3x).

    A draft that fails validation is never published: the tutor dashboard only sees challenges
    that passed. The failure stays in the logs (stdout, validation.json, runs/).
    """
    from flagloop.deployer import deploy as deployer
    from flagloop.validator import validate as validator

    cid = job.challenge_id
    try:
        challenge_dir = materialize(store, cid)
        if isinstance(job, ValidateJob):
            result = validator.validate(challenge_dir, job.attempt)
            store.write_text(f"challenges/{cid}/validation.json", result.model_dump_json(indent=2))
            status = "awaiting_approval" if result.passed else "failed"
            if not result.passed:
                pass_back(store, cid, job.attempt, result.model_dump_json())
        elif isinstance(job, ControlJob) and job.action == "stop":
            deployer.stop_challenge(cid)
            status = "stopped"
        else:  # DeployJob, or ControlJob start/restart: (re)deploy with a fresh container and route
            deployer.deploy(challenge_dir)
            # visible: `make portal-seed` and ctfcli expect it; connection_info: the host Caddy really routes
            challenge_state.mark_deployed(store, cid, f"http://{deployer.challenge_host(cid)}")
            status = "live"
    except Exception:  # noqa: BLE001 - one bad challenge must not stop the worker
        traceback.print_exc()
        status = "failed"
    published = not (isinstance(job, ValidateJob) and status == "failed")
    if published:
        try:
            challenge_state.publish(store, cid, status, repo)
        except Exception:  # noqa: BLE001 - e.g. challenge.yml missing; logged, the loop goes on
            traceback.print_exc()
    print(json.dumps({"job": job.type, "action": getattr(job, "action", None), "challenge_id": cid,
                      "status": status, "published": published}))
    return status


def invoke_generator(payload: dict) -> None:
    import boto3

    function = os.environ.get("FLAGLOOP_GENERATOR_FUNCTION", "flagloop-generator")
    boto3.client("lambda").invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps(payload).encode())


def pass_back(store: Store, challenge_id: str, attempt: int, validation_json: str) -> bool:
    """Failed Docker validation → the generator gets the errors and drafts again (§8).

    At most MAX_ATTEMPTS - 1 pass-backs per request; then the draft is dropped for good (logs only).
    Challenges without a generation request (uploaded by hand, CLI) are never passed back.
    """
    from flagloop.generator.generate import errors_from_validation
    from flagloop.generator.handler import request_key

    if attempt >= MAX_ATTEMPTS or not store.exists(request_key(challenge_id)):
        print(json.dumps({"challenge_id": challenge_id, "final_fail": True, "attempt": attempt}))
        return False
    request = json.loads(store.read_text(request_key(challenge_id)))
    invoke_generator({key: request[key] for key in ("category", "recommendation", "rationale", "day")}
                     | {"validation_attempt": attempt + 1, "errors": errors_from_validation(validation_json),
                        "previous": challenge_id})
    print(json.dumps({"challenge_id": challenge_id, "passed_back": True, "next_attempt": attempt + 1}))
    return True


def rehydrate(store: Store, repo=None) -> list[str]:
    """After an EC2 (re)start or a Caddy restart: bring every live challenge back behind Caddy.

    Caddy keeps routes only in memory, and after a reboot the containers are stopped and get new
    IPs. A running container only needs its route; a stopped one is deployed again.
    """
    from flagloop.deployer import deploy as deployer

    repo = repo if repo is not None else challenge_state.portal_repo()
    if repo is None:
        return []
    deployer.wait_for_caddy()
    restored = []
    for chal in repo.challenges("live"):
        try:
            deployer.restore(materialize(store, chal.id))
            restored.append(chal.id)
        except Exception:  # noqa: BLE001 - one broken challenge must not keep the others offline
            traceback.print_exc()
    print(json.dumps({"rehydrated": restored}))
    return restored


@dataclass
class Watch:
    """What the watchdog remembers per challenge."""

    strikes: int = 0
    restarts: list[float] = field(default_factory=list)


def watchdog(store: Store, watched: dict[str, Watch], repo=None, now: float | None = None) -> list[str]:
    """Replace the container of every live challenge that died or stopped answering /health.

    Healthy challenges are not touched (re-adding their route would interrupt them). Runs between
    jobs, so not while a validation holds the loop.
    """
    from flagloop.deployer import deploy as deployer

    repo = repo if repo is not None else challenge_state.portal_repo()
    if repo is None:
        return []
    now = time.monotonic() if now is None else now
    live = repo.challenges("live")
    if live:
        deployer.ensure_flagsvc()  # without it no challenge can hand out flags
    restarted = []
    for chal in live:
        watch = watched.setdefault(chal.id, Watch())
        name = deployer.container_name(chal.id)
        if deployer.container_running(name):
            if deployer.container_healthy(name):
                watch.strikes = 0
                continue
            watch.strikes += 1
            if watch.strikes < HEALTH_STRIKES:
                continue
        watch.restarts = [t for t in watch.restarts if now - t < RESTART_WINDOW_S]
        if len(watch.restarts) >= MAX_RESTARTS:
            print(json.dumps({"watchdog_gave_up": chal.id, "restarts": len(watch.restarts)}))
            continue
        watch.restarts.append(now)
        watch.strikes = 0
        try:
            deployer.deploy(materialize(store, chal.id))
            restarted.append(chal.id)
        except Exception:  # noqa: BLE001 - one broken challenge must not keep the others offline
            traceback.print_exc()
    if restarted:
        print(json.dumps({"watchdog_restarted": restarted}))
    return restarted


def sync_flag_counts(repo=None) -> dict:
    summary = counts.summarize(FLAG_LOG)
    written = challenge_state.sync_flag_counts(summary, repo)
    print(json.dumps({"flag_counts_synced": written}))
    return summary


def main() -> None:
    import boto3

    queue_url = os.environ["FLAGLOOP_QUEUE_URL"]
    sqs, store = boto3.client("sqs"), default_store()
    rehydrate(store)
    last_sync = 0.0
    last_watch, watched = time.monotonic(), {}  # rehydrate() has just checked everything
    while True:
        resp = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=1, WaitTimeSeconds=20,
                                   VisibilityTimeout=900)
        for msg in resp.get("Messages", []):
            try:
                job = parse_job(msg["Body"])
            except ValueError as err:  # pydantic ValidationError: unknown/old job format; never crash-loop on it
                print(json.dumps({"dropped_message": str(err)[:300]}))
            else:
                handle(job, store)
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
        if time.monotonic() - last_sync > SYNC_EVERY_S:
            sync_flag_counts()
            last_sync = time.monotonic()
        if time.monotonic() - last_watch > WATCH_EVERY_S:
            try:
                watchdog(store, watched)
            except Exception:  # noqa: BLE001 - e.g. DynamoDB or Docker hiccup; the job loop goes on
                traceback.print_exc()
            last_watch = time.monotonic()


if __name__ == "__main__":
    main()
