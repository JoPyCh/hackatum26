"""Worker + generator handler publish the portal state (live AWS run 2026-11-28: G3, S0, D2, R10, S2b).

No Docker, no AWS: validate/deploy and SQS are faked; the store is a LocalStore with a real
generated challenge.
"""

import json
import shutil
from pathlib import Path

import yaml

from flagloop import challenge_state, worker
from flagloop.generator import handler as gen_handler
from flagloop.schemas import ChallengeYml, DeployJob, Meta, ValidateJob, ValidationResult
from flagloop.storage import LocalStore
from tests.conftest import doc_example

CID = "2026-11-28-library-catalog-sqli"


class FakeRepo:
    def __init__(self):
        self.challenges, self.counts = {}, {}

    def upsert_challenge(self, challenge):
        self.challenges[challenge.id] = challenge

    def upsert_flag_counts(self, challenge_id, counts):
        self.counts[challenge_id] = counts


def store_with_challenge(tmp_path) -> LocalStore:
    """CID written from the SQLi template's fallback (challenges/generated/ is not in git)."""
    from datetime import date

    from flagloop.generator import generate as gen

    store = LocalStore(tmp_path)
    original = gen.new_challenge_id
    gen.new_challenge_id = lambda today, slug: CID
    try:
        gen.materialize_from_template(store, "web-sqli-flask", today=date(2026, 11, 28), difficulty=1)  # easy: shows hints
    finally:
        gen.new_challenge_id = original
    return store


def result(passed: bool) -> ValidationResult:
    return ValidationResult(challenge_id=CID, attempt=1, passed=passed,
                            checks={"V1": {"passed": passed, "detail": "" if passed else "broken"}})


def test_passed_validation_publishes_awaiting_approval_with_rationale(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr("flagloop.validator.validate.validate", lambda d, attempt: result(True))

    assert worker.handle(ValidateJob(challenge_id=CID, attempt=1), store, repo) == "awaiting_approval"

    chal = repo.challenges[CID]
    meta = Meta.model_validate_json(store.read_text(f"challenges/{CID}/meta.json"))
    assert chal.status == "awaiting_approval" and chal.name == "Bookstore Search"  # the template fallback's name
    assert chal.rationale == meta.rationale and chal.hints and chal.connection_info.startswith("http://")
    assert store.exists(f"challenges/{CID}/validation.json")


def test_failed_validation_is_not_published(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr("flagloop.validator.validate.validate", lambda d, attempt: result(False))
    assert worker.handle(ValidateJob(challenge_id=CID, attempt=1), store, repo) == "failed"
    assert CID not in repo.challenges  # dashboard never sees it; logs + validation.json only
    assert store.exists(f"challenges/{CID}/validation.json")


def test_validation_crash_is_not_published(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")

    def boom(d, attempt):
        raise RuntimeError("docker build failed")

    monkeypatch.setattr("flagloop.validator.validate.validate", boom)
    assert worker.handle(ValidateJob(challenge_id=CID, attempt=1), store, repo) == "failed"
    assert CID not in repo.challenges


def test_deploy_marks_visible_and_live_so_portal_seed_accepts_it(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setenv("FLAGLOOP_CHALLENGE_DOMAIN", "203.0.113.10.nip.io")
    assert "localhost" in store.read_text(f"challenges/{CID}/challenge.yml")  # made locally (CLI)
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    deployed = []
    monkeypatch.setattr("flagloop.deployer.deploy.deploy", lambda d: deployed.append(d.name))

    assert worker.handle(DeployJob(challenge_id=CID), store, repo) == "live"

    assert deployed == [CID] and repo.challenges[CID].status == "live"
    yml = ChallengeYml.model_validate(yaml.safe_load(store.read_text(f"challenges/{CID}/challenge.yml")))
    expected = f"http://{CID}.203.0.113.10.nip.io"  # the host Caddy routes, not the generator's localhost
    assert yml.state == "visible" and yml.connection_info == expected  # preconditions of seed_live_challenge
    assert repo.challenges[CID].connection_info == expected  # launch links point at the real host


def test_deploy_error_publishes_failed_and_does_not_raise(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")

    def boom(d):
        raise RuntimeError("docker build failed")

    monkeypatch.setattr("flagloop.deployer.deploy.deploy", boom)
    assert worker.handle(DeployJob(challenge_id=CID), store, repo) == "failed"
    assert repo.challenges[CID].status == "failed"
    yml = yaml.safe_load(store.read_text(f"challenges/{CID}/challenge.yml"))
    assert yml["state"] == "hidden"  # not deployed → not visible


def test_job_for_missing_challenge_does_not_kill_the_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    assert worker.handle(DeployJob(challenge_id="2026-01-01-missing"), LocalStore(tmp_path), FakeRepo()) == "failed"


def test_flag_counts_are_synced_per_challenge(tmp_path, monkeypatch):
    log = tmp_path / "flags.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in [
        {"challenge_id": CID, "actor": "ualice", "ts": 1}, {"challenge_id": CID, "actor": "ualice", "ts": 2},
        {"challenge_id": CID, "actor": "cabcdefghij", "ts": 3}, {"challenge_id": "other", "actor": "ubob", "ts": 4},
    ]))
    monkeypatch.setattr(worker, "FLAG_LOG", log)
    repo = FakeRepo()
    worker.sync_flag_counts(repo)
    assert repo.counts == {CID: {"flags_generated": 3, "flag_actors": 2}, "other": {"flags_generated": 1, "flag_actors": 1}}


def test_without_table_nothing_is_written(tmp_path, monkeypatch):
    monkeypatch.delenv("FLAGLOOP_TABLE", raising=False)
    assert challenge_state.publish(store_with_challenge(tmp_path), CID, "live") is False
    assert challenge_state.sync_flag_counts({CID: {"flags_generated": 1, "flag_actors": 1}}) == 0


def test_generator_handler_enqueues_validate_job_without_publishing(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setattr(gen_handler, "default_store", lambda: store)
    monkeypatch.setattr(gen_handler, "generate", lambda *a, **k: CID)
    monkeypatch.setattr(challenge_state, "portal_repo", lambda: repo)
    sent = []

    class FakeSQS:
        def send_message(self, QueueUrl, MessageBody):
            sent.append((QueueUrl, MessageBody))

    monkeypatch.setattr("boto3.client", lambda name, **kw: FakeSQS())
    monkeypatch.setenv("FLAGLOOP_QUEUE_URL", "https://sqs.example/q")
    event = {"category": "web", "recommendation": {"difficulty_delta": 0, "next_mode": "break", "vuln_class": ""},
             "rationale": "Because.", "day": 1}

    assert gen_handler.handler(event, None) == {"challenge_id": CID, "validation_attempt": 1, "validate_queued": True}
    assert repo.challenges == {}  # only a passed validation reaches the portal
    assert sent and ValidateJob.model_validate_json(sent[0][1]) == ValidateJob(challenge_id=CID, attempt=1)


# --- §8 pass-back: failed Docker validation → generator, max. 2 times ----------------------------------

REQUEST = {"category": "web", "recommendation": {"difficulty_delta": 0, "next_mode": "break", "vuln_class": "sqli"},
           "rationale": "Because.", "day": 3}


def failing_validation(monkeypatch, tmp_path, store):
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr("flagloop.validator.validate.validate", lambda d, attempt: ValidationResult(
        challenge_id=CID, attempt=attempt, passed=False,
        checks={"V1": {"passed": True, "detail": ""}, "V4": {"passed": False, "detail": "solve.py printed no flag"}}))
    invoked = []
    monkeypatch.setattr(worker, "invoke_generator", invoked.append)
    store.write_text(f"requests/{CID}.json", json.dumps(REQUEST | {"validation_attempt": 1, "previous": None}))
    return invoked


def test_failed_validation_is_passed_back_with_the_errors(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    invoked = failing_validation(monkeypatch, tmp_path, store)

    assert worker.handle(ValidateJob(challenge_id=CID, attempt=1), store, repo) == "failed"

    assert len(invoked) == 1
    payload = invoked[0]
    assert {k: payload[k] for k in REQUEST} == REQUEST  # same request as the first draft
    assert payload["validation_attempt"] == 2 and payload["previous"] == CID
    assert payload["errors"] == "V4: solve.py printed no flag"  # only the failed checks


def test_second_failure_is_passed_back_once_more(tmp_path, monkeypatch):
    store = store_with_challenge(tmp_path)
    invoked = failing_validation(monkeypatch, tmp_path, store)
    worker.handle(ValidateJob(challenge_id=CID, attempt=2), store, FakeRepo())
    assert [p["validation_attempt"] for p in invoked] == [3]


def test_third_failure_is_final(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    invoked = failing_validation(monkeypatch, tmp_path, store)
    assert worker.handle(ValidateJob(challenge_id=CID, attempt=3), store, repo) == "failed"
    assert invoked == [] and CID not in repo.challenges


def test_challenge_without_generation_request_is_not_passed_back(tmp_path, monkeypatch):
    store = store_with_challenge(tmp_path)
    invoked = failing_validation(monkeypatch, tmp_path, store)
    store_path = tmp_path / "requests" / f"{CID}.json"
    store_path.unlink()
    worker.handle(ValidateJob(challenge_id=CID, attempt=1), store, FakeRepo())
    assert invoked == []


def test_passed_validation_is_not_passed_back(tmp_path, monkeypatch):
    store = store_with_challenge(tmp_path)
    invoked = failing_validation(monkeypatch, tmp_path, store)
    monkeypatch.setattr("flagloop.validator.validate.validate", lambda d, attempt: result(True))
    worker.handle(ValidateJob(challenge_id=CID, attempt=1), store, FakeRepo())
    assert invoked == []


def test_generator_handler_takes_the_pass_back(tmp_path, monkeypatch):
    store, repo = LocalStore(tmp_path), FakeRepo()
    seen = {}

    def fake_generate(store_, **kw):
        seen.update(kw)
        return CID

    monkeypatch.setattr(gen_handler, "default_store", lambda: store)
    monkeypatch.setattr(gen_handler, "generate", fake_generate)
    monkeypatch.setattr(challenge_state, "publish", lambda *a, **k: True)
    queued = []
    monkeypatch.setattr(gen_handler, "enqueue_validation", lambda cid, attempt: queued.append(attempt) or True)

    out = gen_handler.handler(REQUEST | {"validation_attempt": 3, "errors": "V4: no flag", "previous": "old-id"}, None)

    assert out["validation_attempt"] == 3 and queued == [3]  # the ValidateJob carries the attempt on
    assert "V4: no flag" in seen["errors"] and "attempt 2 of 3" in seen["errors"]
    stored = json.loads(store.read_text(f"requests/{CID}.json"))
    assert {k: stored[k] for k in REQUEST} == REQUEST and stored["validation_attempt"] == 3


def test_validation_errors_reach_the_generator_prompt(tmp_path, monkeypatch):
    from flagloop import llm
    from flagloop.generator import generate as gen

    prompts = []

    def fake_structured(task, system, user, output):
        prompts.append(user)
        raise RuntimeError("stop after the first prompt")

    monkeypatch.setattr(llm, "structured", fake_structured)
    rec = gen.Recommendation(difficulty_delta=0, next_mode="break", vuln_class="sqli")
    try:
        gen.generate(LocalStore(tmp_path), "web", rec, "Because.", 1, gen.date(2026, 11, 29), errors="V4: no flag")
    except RuntimeError:
        pass
    assert "V4: no flag" in prompts[0] and "Fix exactly these problems" in prompts[0]


# --- persistence: live challenges come back after an EC2 / Caddy restart ----------------------------------


class LiveRepo:
    def __init__(self, ids):
        self.ids = ids

    def challenges(self, status=None):
        from flagloop.portal.repo import Challenge
        return [Challenge(i, i, "", f"http://{i}", "live") for i in self.ids] if status == "live" else []


def test_rehydrate_restores_every_live_challenge_and_survives_a_broken_one(tmp_path, monkeypatch):
    store = store_with_challenge(tmp_path)
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr("flagloop.deployer.deploy.wait_for_caddy", lambda: True)
    restored = []

    def fake_restore(d):
        if d.name != CID:
            raise RuntimeError("meta.json missing")
        restored.append(d.name)

    monkeypatch.setattr("flagloop.deployer.deploy.restore", fake_restore)
    assert worker.rehydrate(store, LiveRepo(["2026-01-01-broken", CID])) == [CID]
    assert restored == [CID]


def test_restore_only_reroutes_a_running_container(tmp_path, monkeypatch):
    from flagloop.deployer import deploy as deployer

    d = tmp_path / CID
    store_with_challenge(tmp_path / "s")
    shutil.copytree(tmp_path / "s" / "challenges" / "generated" / CID, d)
    routes, deploys = [], []
    monkeypatch.setattr(deployer, "container_running", lambda name: True)
    monkeypatch.setattr(deployer, "container_ip", lambda name: "172.18.0.9")
    monkeypatch.setattr(deployer, "add_caddy_route", lambda cid, up: routes.append((cid, up)))
    monkeypatch.setattr(deployer, "deploy", lambda d: deploys.append(d))
    deployer.restore(d)
    assert routes == [(CID, "172.18.0.9:5000")] and deploys == []

    monkeypatch.setattr(deployer, "container_running", lambda name: name == "flagsvc")  # after a reboot
    deployer.restore(d)
    assert deploys == [d]


def test_caddy_restart_triggers_the_worker_rehydrate():
    unit = Path("infra/ec2/caddy.service").read_text()
    assert "ExecStartPost=+/usr/bin/systemctl --no-block try-restart flagloop-worker.service" in unit
    assert "FLAGLOOP_GENERATOR_FUNCTION=${GENERATOR_FUNCTION}" in Path("infra/ec2/bootstrap.sh").read_text()


def test_v4_failure_always_explains_itself():
    """Live run 2026-11-28: a solve.py that printed no flag gave the generator only 'V4: ' to work with."""
    from flagloop.validator.validate import v4_detail

    quiet = v4_detail(0, "no flag here", "")
    assert "not a valid flag" in quiet and "'no flag here'" in quiet
    crashed = v4_detail(1, "", "Traceback ... ConnectionError")
    assert "exited with code 1" in crashed and "ConnectionError" in crashed


# --- tutor task controls: stop / start / restart ------------------------------------------------------


def test_control_job_round_trips_through_the_queue_format():
    from flagloop.schemas import ControlJob, parse_job

    job = ControlJob(challenge_id=CID, action="restart")
    assert parse_job(job.model_dump_json()) == job


def test_stop_removes_route_and_container_and_publishes_stopped(tmp_path, monkeypatch):
    store, repo = store_with_challenge(tmp_path), FakeRepo()
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    stopped, deployed = [], []
    monkeypatch.setattr("flagloop.deployer.deploy.stop_challenge", stopped.append)
    monkeypatch.setattr("flagloop.deployer.deploy.deploy", deployed.append)
    from flagloop.schemas import ControlJob

    assert worker.handle(ControlJob(challenge_id=CID, action="stop"), store, repo) == "stopped"
    assert stopped == [CID] and deployed == [] and repo.challenges[CID].status == "stopped"


def test_start_and_restart_redeploy_and_publish_live(tmp_path, monkeypatch):
    from flagloop.schemas import ControlJob

    store = store_with_challenge(tmp_path)
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    monkeypatch.setenv("FLAGLOOP_CHALLENGE_DOMAIN", "203.0.113.10.nip.io")
    deployed = []
    monkeypatch.setattr("flagloop.deployer.deploy.deploy", lambda d: deployed.append(d.name))
    for action in ("start", "restart"):
        repo = FakeRepo()
        assert worker.handle(ControlJob(challenge_id=CID, action=action), store, repo) == "live"
        assert repo.challenges[CID].status == "live"
    assert deployed == [CID, CID]


def test_stopped_challenges_are_not_rehydrated(tmp_path, monkeypatch):
    class Repo:
        def challenges(self, status=None):
            return []  # repo.challenges("live") excludes stopped ones

    monkeypatch.setattr("flagloop.deployer.deploy.wait_for_caddy", lambda: True)
    assert worker.rehydrate(LocalStore(tmp_path), Repo()) == []


def test_worker_drops_messages_it_cannot_parse(monkeypatch, tmp_path):
    """An unknown job (e.g. a newer format reaching an older worker) must not crash-loop the worker."""
    deleted, handled = [], []

    class StopLoop(Exception):
        pass

    class FakeSQS:
        calls = 0

        def receive_message(self, **kw):
            FakeSQS.calls += 1
            if FakeSQS.calls > 1:
                raise StopLoop
            return {"Messages": [{"Body": '{"type": "teleport", "challenge_id": "x"}', "ReceiptHandle": "r1"}]}

        def delete_message(self, QueueUrl, ReceiptHandle):
            deleted.append(ReceiptHandle)

    monkeypatch.setenv("FLAGLOOP_QUEUE_URL", "https://sqs.example/q")
    monkeypatch.setattr("boto3.client", lambda name, **kw: FakeSQS())
    monkeypatch.setattr(worker, "default_store", lambda: LocalStore(tmp_path))
    monkeypatch.setattr(worker, "rehydrate", lambda store: [])
    monkeypatch.setattr(worker, "handle", lambda job, store: handled.append(job))
    import pytest as _pytest
    with _pytest.raises(StopLoop):
        worker.main()
    assert deleted == ["r1"] and handled == []


def test_generator_handler_builds_on_the_last_challenge_also_on_pass_back(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)  # self-contained: challenges/generated/ is not in git
    store.write_text(f"challenges/{CID}/meta.json",
                     Meta.model_validate(doc_example("7.5") | {"id": CID, "difficulty": 3}).model_dump_json())
    seen = []
    monkeypatch.setattr(gen_handler, "default_store", lambda: store)
    monkeypatch.setattr(gen_handler, "generate", lambda store_, **kw: seen.append(kw["previous_difficulty"]) or "2026-11-29-new-0001")
    monkeypatch.setattr(gen_handler, "enqueue_validation", lambda cid, attempt: True)
    difficulty = 3

    gen_handler.handler(REQUEST | {"last_challenge_id": CID}, None)
    # The worker forwards only the fixed keys; the id comes back from the failed draft's request.
    gen_handler.handler(REQUEST | {"validation_attempt": 2, "errors": "V4", "previous": "2026-11-29-new-0001"}, None)
    gen_handler.handler(REQUEST | {"last_challenge_id": "../etc"}, None)  # not an id → base difficulty

    assert seen == [difficulty, difficulty, None]


def watchdog_setup(tmp_path, monkeypatch, running=True, healthy=True):
    from flagloop.deployer import deploy as deployer

    calls = []
    state = {"running": running, "healthy": healthy}
    monkeypatch.setattr(worker, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(deployer, "ensure_flagsvc", lambda: None)
    monkeypatch.setattr(deployer, "container_running", lambda name: state["running"])
    monkeypatch.setattr(deployer, "container_healthy", lambda name: state["healthy"])
    monkeypatch.setattr(deployer, "deploy", lambda d: calls.append(d.name))
    return store_with_challenge(tmp_path), state, calls


def test_watchdog_leaves_healthy_challenges_alone(tmp_path, monkeypatch):
    store, _, calls = watchdog_setup(tmp_path, monkeypatch)
    assert worker.watchdog(store, {}, LiveRepo([CID]), now=0) == [] and calls == []


def test_watchdog_replaces_a_dead_container_at_once_but_stops_a_crash_loop(tmp_path, monkeypatch):
    store, _, calls = watchdog_setup(tmp_path, monkeypatch, running=False)
    watched = {}
    for now in (0, 60, 120, 180, 240):
        worker.watchdog(store, watched, LiveRepo([CID]), now=now)
    assert calls == [CID] * worker.MAX_RESTARTS
    assert worker.watchdog(store, watched, LiveRepo([CID]), now=1000) == [CID]  # window over: try again


def test_watchdog_needs_two_failed_health_checks_in_a_row(tmp_path, monkeypatch):
    store, state, calls = watchdog_setup(tmp_path, monkeypatch, healthy=False)
    watched = {}
    worker.watchdog(store, watched, LiveRepo([CID]), now=0)
    state["healthy"] = True
    worker.watchdog(store, watched, LiveRepo([CID]), now=60)
    state["healthy"] = False
    worker.watchdog(store, watched, LiveRepo([CID]), now=120)
    assert calls == []
    worker.watchdog(store, watched, LiveRepo([CID]), now=180)
    assert calls == [CID]
