from datetime import date

from flagloop.adapter import handler as adapter_module
from flagloop.portal.repo import Challenge
from flagloop.schemas import Meta
from tests.conftest import doc_example


class FakeStore:
    def __init__(self, meta: Meta):
        self.meta = meta
        self.writes = {}

    def read_text(self, key):
        if key.endswith("meta.json"):
            return self.meta.model_dump_json()
        raise FileNotFoundError(key)

    def write_text(self, key, text):
        self.writes[key] = text

    def list(self, prefix):
        return []


class FakeRepo:
    def __init__(self, challenge):
        self._challenge = challenge

    def challenge(self, challenge_id):
        return self._challenge if challenge_id == self._challenge.id else None

    def challenges(self, status=None):
        return [self._challenge] if status in (None, self._challenge.status) else []

    def challenge_stats(self, challenge_id):
        return {"participants": 4, "solves": 3, "foreign_flags": 1}

    def hint_unlock_count(self, challenge_id):
        return 2

    def flag_counts(self, challenge_id):
        return {"flags_generated": 5, "flag_actors": 4}


def fake_structured(task, system, user, output):
    if task == "report":
        return adapter_module.TeacherSummary(summary="Mitigation is the main gap.")
    return adapter_module.Rationale(rationale="Next step")


def test_adapter_builds_report_and_sends_recommendation_to_generator(monkeypatch):
    meta = Meta.model_validate(doc_example("7.5"))
    store = FakeStore(meta)
    repo = FakeRepo(Challenge(meta.id, "Challenge", "Description", "http://challenge", "live"))
    monkeypatch.setattr(adapter_module, "default_store", lambda: store)
    monkeypatch.setattr(adapter_module.DynamoRepo, "from_env", lambda: repo)
    monkeypatch.setattr(adapter_module.llm, "structured", fake_structured)
    payloads = []
    monkeypatch.setattr(adapter_module, "_invoke_generator", lambda payload: payloads.append(payload) or True)

    result = adapter_module.handler({"challenge_id": meta.id}, object())

    assert result["generator_queued"] is True
    assert result["report"] == f"reports/{meta.id}.json"
    assert store.writes[result["report"]]
    assert payloads[0]["category"] == meta.category
    assert payloads[0]["recommendation"]["vuln_class"]
    assert payloads[0]["day"] == meta.day + 1
    assert payloads[0]["last_challenge_id"] == meta.id  # the generator builds the difficulty on it


def setup_daily(monkeypatch, status="live", structured=fake_structured):
    meta = Meta.model_validate(doc_example("7.5"))
    store = FakeStore(meta)
    repo = FakeRepo(Challenge(meta.id, "Challenge", "Description", "http://challenge", status))
    monkeypatch.setattr(adapter_module, "default_store", lambda: store)
    monkeypatch.setattr(adapter_module.DynamoRepo, "from_env", lambda: repo)
    monkeypatch.setattr(adapter_module.llm, "structured", structured)
    payloads = []
    monkeypatch.setattr(adapter_module, "_invoke_generator", lambda payload: payloads.append(payload) or True)
    return meta, store, payloads


def test_scheduler_input_picks_newest_live_challenge(monkeypatch):
    meta, store, payloads = setup_daily(monkeypatch)
    result = adapter_module.handler({}, object())  # EventBridge sends Input "{}"
    assert result["report"] == f"reports/{meta.id}.json"
    assert payloads and payloads[0]["day"] == meta.day + 1


def test_scheduler_input_without_live_challenge_skips(monkeypatch):
    _, store, payloads = setup_daily(monkeypatch, status="awaiting_approval")
    assert adapter_module.handler({}, object()) == {"skipped": "no live challenge", "generator_queued": False}
    assert not payloads and not store.writes


def test_teacher_summary_is_stored_next_to_report(monkeypatch):
    import json
    meta, store, _ = setup_daily(monkeypatch)
    adapter_module.handler({"challenge_id": meta.id}, object())
    stored = json.loads(store.writes[adapter_module.summary_key(meta.id)])
    assert stored == {"challenge_id": meta.id, "summary": "Mitigation is the main gap."}


def test_report_only_targets_stopped_challenge_without_invoking_generator(monkeypatch):
    def summary_only(task, system, user, output):
        assert task == "report"
        return fake_structured(task, system, user, output)

    meta, store, payloads = setup_daily(monkeypatch, status="stopped", structured=summary_only)
    result = adapter_module.handler({"challenge_id": meta.id, "report_only": True}, object())

    assert result["report"] == f"reports/{meta.id}.json"
    assert result["report"] in store.writes
    assert adapter_module.summary_key(meta.id) in store.writes
    assert result["generator_queued"] is False and not payloads


def test_teacher_summary_failure_does_not_block_next_day(monkeypatch):
    def failing(task, system, user, output):
        if task == "report":
            raise RuntimeError("bedrock down")
        return fake_structured(task, system, user, output)

    meta, store, payloads = setup_daily(monkeypatch, structured=failing)
    result = adapter_module.handler({"challenge_id": meta.id}, object())
    assert result["generator_queued"] is True and payloads
    assert adapter_module.summary_key(meta.id) not in store.writes


def test_newest_live_uses_day_not_id_order():
    """Fast-forward: several days on one date; the newer slug sorts first alphabetically."""
    base = Meta.model_validate(doc_example("7.5"))
    day1 = base.model_copy(update={"id": "2026-11-29-sqli-bookstore", "day": 1})
    day2 = base.model_copy(update={"id": "2026-11-29-blind-library", "day": 2})

    class Store:
        def read_text(self, key):
            for meta in (day1, day2):
                if key == f"challenges/{meta.id}/meta.json":
                    return meta.model_dump_json()
            raise FileNotFoundError(key)

    assert adapter_module.newest_live(Store(), [day1.id, day2.id]) == day2.id
