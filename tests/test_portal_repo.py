"""Focused unit tests for the portal's in-memory and DynamoDB repositories."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from boto3.dynamodb.conditions import ConditionBase

from flagloop.portal.repo import Challenge, DynamoRepo, MemoryRepo, User, Writeup
from flagloop.grader.grade import finalize_grade
from flagloop.schemas import RubricAssessment

FEEDBACK = {criterion: "Feedback" for criterion in (
    "root_cause", "exploitation", "impact", "mitigation", "clarity"
)}


def _grade(writeup_id: str, user: str, challenge_id: str):
    assessment = RubricAssessment(
        scores={"root_cause": 2, "exploitation": 3, "impact": 2, "mitigation": 4, "clarity": 3},
        feedback=FEEDBACK,
        misconceptions=["Escaping is enough"],
    )
    return finalize_grade(assessment, writeup_id, user, challenge_id, solved=True, foreign_flag=False)


class ConditionalCheckFailed(Exception):
    pass


class FakeExceptions:
    ConditionalCheckFailedException = ConditionalCheckFailed


class FakeClient:
    exceptions = FakeExceptions


class FakeMeta:
    client = FakeClient()


def _condition_matches(condition: ConditionBase, item: dict) -> bool:
    expression = condition.get_expression()
    operator = expression["operator"]
    values = expression["values"]
    if operator == "AND":
        return _condition_matches(values[0], item) and _condition_matches(values[1], item)
    if operator == "OR":
        return _condition_matches(values[0], item) or _condition_matches(values[1], item)
    if operator == "attribute_not_exists":
        return values[0].name not in item
    if operator == "attribute_exists":
        return values[0].name in item
    left, right = values
    actual = item.get(left.name)
    if operator == "=":
        return actual == right
    if operator == ">=":
        return actual >= right
    if operator == "begins_with":
        return actual.startswith(right)
    raise AssertionError(f"unsupported condition operator: {operator}")


class FakeTable:
    def __init__(self, page_size: int = 2, initial_read_barrier: threading.Barrier | None = None) -> None:
        self.name = "test-table"
        self.meta = FakeMeta()
        self.items: dict[tuple[str, str], dict] = {}
        self.lock = threading.Lock()
        self.page_size = page_size
        self.initial_read_barrier = initial_read_barrier
        self._barrier_threads: set[int] = set()
        self.consistent_reads = 0

    @staticmethod
    def _key(key: dict) -> tuple[str, str]:
        return key["pk"], key["sk"]

    def get_item(self, *, Key: dict, ConsistentRead: bool = False) -> dict:
        item_key = self._key(Key)
        with self.lock:
            self.consistent_reads += int(ConsistentRead)
            item = self.items.get(item_key)
            result = {"Item": dict(item)} if item is not None else {}
            should_wait = (
                self.initial_read_barrier is not None
                and item_key[0].startswith("RATE#")
                and item is None
                and threading.get_ident() not in self._barrier_threads
            )
            if should_wait:
                self._barrier_threads.add(threading.get_ident())
        if should_wait:
            self.initial_read_barrier.wait(timeout=5)
        return result

    def put_item(self, *, Item: dict, ConditionExpression: ConditionBase | None = None) -> dict:
        item_key = self._key(Item)
        with self.lock:
            old = self.items.get(item_key, {})
            if ConditionExpression is not None and not _condition_matches(ConditionExpression, old):
                raise ConditionalCheckFailed()
            self.items[item_key] = dict(Item)
        return {}

    def query(self, *, KeyConditionExpression: ConditionBase, ExclusiveStartKey: dict | None = None,
              ConsistentRead: bool = False) -> dict:
        with self.lock:
            self.consistent_reads += int(ConsistentRead)
            matching = [dict(item) for item in self.items.values()
                        if _condition_matches(KeyConditionExpression, item)]
        matching.sort(key=lambda item: item["sk"])
        if ExclusiveStartKey is not None:
            start = self._key(ExclusiveStartKey)
            matching = [item for item in matching if self._key(item) > start]
        page, remaining = matching[:self.page_size], matching[self.page_size:]
        result = {"Items": page}
        if remaining:
            result["LastEvaluatedKey"] = {"pk": page[-1]["pk"], "sk": page[-1]["sk"]}
        return result

    def update_item(self, *, Key: dict, UpdateExpression: str, ExpressionAttributeValues: dict,
                    ExpressionAttributeNames: dict | None = None,
                    ConditionExpression: ConditionBase | None = None) -> dict:
        item_key = self._key(Key)
        if UpdateExpression.startswith("ADD "):
            field_alias, value_alias = UpdateExpression.removeprefix("ADD ").split()
            field, value = ExpressionAttributeNames[field_alias], ExpressionAttributeValues[value_alias]
            with self.lock:
                item = self.items.get(item_key, dict(Key))
                self.items[item_key] = {**item, field: item.get(field, 0) + value}
            return {}
        names = ExpressionAttributeNames or {}
        assignments = (assignment.split(" = ") for assignment in UpdateExpression.removeprefix("SET ").split(", "))
        updates = {names.get(field, field.removeprefix("#")): ExpressionAttributeValues[value]
                   for field, value in assignments}
        with self.lock:
            item = self.items.get(item_key, dict(Key))
            if ConditionExpression is not None and not _condition_matches(ConditionExpression, item):
                raise ConditionalCheckFailed()
            self.items[item_key] = {**item, **updates}
        return {}


def test_dynamo_user_tokens_are_hashed_and_can_be_seeded():
    table = FakeTable()
    repo = DynamoRepo(table)
    user = User("u1", "Alice", "student")

    repo.upsert_user("unguessable-login-token", user)

    expected_pk = "USER#" + hashlib.sha256(b"unguessable-login-token").hexdigest()
    assert repo.user_by_token("unguessable-login-token") == user
    assert repo.user_by_token("wrong-token") is None
    assert (expected_pk, "PROFILE") in table.items
    assert all("unguessable-login-token" not in str(item) for item in table.items.values())
    assert table.consistent_reads == 2


def test_dynamo_challenge_summaries_status_and_counts_are_queryable():
    table = FakeTable(page_size=1)
    repo = DynamoRepo(table)
    live = Challenge("2026-11-28-sqli-one", "SQLi one", "Description", "http://one", "live", ["Hint"], "Why today")
    draft = Challenge("2026-11-28-sqli-two", "SQLi two", "Description", "http://two", "generating")
    repo.upsert_challenge(live)
    repo.upsert_challenge(draft)
    repo.upsert_flag_counts(live.id, {"flags_generated": 12, "flag_actors": 8})

    assert repo.challenge(live.id) == live
    assert repo.challenges("live") == [live]
    assert len(repo.challenges()) == 2
    assert repo.flag_counts(live.id) == {"flags_generated": 12, "flag_actors": 8}
    assert repo.flag_counts(draft.id) == {"flags_generated": 0, "flag_actors": 0}
    assert table.consistent_reads > 0

    repo.set_status(draft.id, "live")
    assert repo.challenge(draft.id).status == "live"


def test_dynamo_challenge_deadline_survives_worker_summary_updates():
    repo = DynamoRepo(FakeTable())
    challenge = Challenge("daily", "Daily", "Description", "http://daily", "live", deadline_at=1_800_000_000)
    repo.upsert_challenge(challenge)
    repo.upsert_challenge(Challenge("daily", "Daily", "Description", "http://daily", "stopped"))

    assert repo.challenge("daily").deadline_at == 1_800_000_000
    assert repo.challenge("daily").status == "stopped"


def test_dynamo_end_time_survives_worker_replacing_challenge_item():
    table = FakeTable()
    repo = DynamoRepo(table)
    challenge = Challenge("daily", "Daily", "Description", "http://daily", "deploying")
    repo.upsert_challenge(challenge)
    repo.set_end_time("daily", 1_800_000_000)
    assert repo.challenge("daily").deadline_at is None

    challenge.status = "stopped"
    table.put_item(Item=repo._challenge_item(challenge))

    assert repo.challenge("daily").deadline_at == 1_800_000_000
    assert repo.challenges()[0].deadline_at == 1_800_000_000


def test_dynamo_deployment_claim_checks_approval_and_status():
    table = FakeTable()
    repo = DynamoRepo(table)
    challenge = Challenge("daily", "Daily", "Description", "http://daily", "awaiting_approval")
    table.put_item(Item=repo._challenge_item(challenge))  # legacy row without the approval field
    approve = dict(expected_status="awaiting_approval", expected_approved=False,
                   status="awaiting_approval", approved=True)
    start = dict(expected_status="awaiting_approval", expected_approved=True,
                 status="deploying", approved=False)
    assert not repo.transition_deployment("daily", **start)
    assert repo.transition_deployment("daily", **approve)
    assert not repo.transition_deployment("daily", **approve)
    assert repo.transition_deployment("daily", **start)
    assert not repo.transition_deployment("daily", **start)
    assert repo.challenge("daily").status == "deploying"
    with pytest.raises(KeyError):
        repo.set_status("2026-11-28-missing", "live")


def test_dynamo_submission_history_solved_state_and_writeup_grades():
    table = FakeTable(page_size=1)
    repo = DynamoRepo(table)
    challenge_id = "2026-11-28-sqli-one"
    repo.record_submission("u1", challenge_id, "invalid")
    repo.record_submission("u1", challenge_id, "solved")
    repo.record_submission("u2", challenge_id, "foreign")
    repo.record_participation("u3", challenge_id)

    assert repo.recent_submissions("u1", challenge_id, 60) == 2
    assert repo.has_solved("u1", challenge_id)
    assert not repo.has_foreign_flag("u1", challenge_id)
    assert not repo.has_solved("u2", challenge_id)
    assert repo.has_foreign_flag("u2", challenge_id)
    assert repo.challenge_stats(challenge_id) == {"participants": 3, "solves": 1, "foreign_flags": 1}
    submission_items = [item for item in table.items.values()
                        if item.get("challenge_id") == challenge_id and item.get("result") != "visit"]
    assert all(isinstance(item["timestamp_ms"], int) for item in submission_items)
    assert all(not any(isinstance(value, float) for value in item.values()) for item in submission_items)

    repo.save_writeup(Writeup("w1", "u1", challenge_id, "Root cause and mitigation."))
    repo.save_writeup(Writeup("w2", "u2", challenge_id, "Other writeup."))
    grade = _grade("w1", "u1", challenge_id)
    repo.attach_grade(challenge_id, "w1", grade)

    stored_writeup = table.items[(f"WRITEUPS#{challenge_id}", "WRITEUP#w1")]
    assert "text" not in stored_writeup
    assert repo.writeups(challenge_id, "u1") == [
        Writeup("w1", "u1", challenge_id, None, grade.model_dump(mode="json"))
    ]
    assert repo.learning_profile("u1")["misconceptions"] == ["Escaping is enough"]
    assert len(repo.writeups(challenge_id)) == 2


def test_dynamo_writeups_survive_decimal_round_trip():
    """DynamoDB deserializes every Number as decimal.Decimal, which `| tojson` in the template
    cannot serialize (live bug, 2026-11-28: every student with a real grade got a bare 500 on
    their own challenge page). FakeTable keeps whatever type is stored, so Decimal has to be put
    in explicitly to reproduce it."""
    from decimal import Decimal

    table = FakeTable()
    repo = DynamoRepo(table)
    challenge_id = "2026-11-28-decimal-one"
    repo.save_writeup(Writeup("w1", "u1", challenge_id, "text"))
    grade = _grade("w1", "u1", challenge_id)
    repo.attach_grade(challenge_id, "w1", grade)

    # Simulate what a real DynamoDB read returns: every int/float becomes a Decimal.
    def decimalize(value):
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return Decimal(str(value))
        if isinstance(value, dict):
            return {k: decimalize(v) for k, v in value.items()}
        if isinstance(value, list):
            return [decimalize(v) for v in value]
        return value

    key = (f"WRITEUPS#{challenge_id}", "WRITEUP#w1")
    table.items[key] = decimalize(table.items[key])
    assert isinstance(table.items[key]["grade"]["scores"]["mitigation"], Decimal)  # the stored row really has one

    writeups = repo.writeups(challenge_id, "u1")
    assert writeups == [Writeup("w1", "u1", challenge_id, None, grade.model_dump(mode="json"))]
    json.dumps(writeups[0].grade)  # must not raise TypeError: Object of type Decimal is not JSON serializable


def test_memory_repo_reservation_is_thread_safe():
    repo = MemoryRepo()
    writeup = Writeup("w1", "u1", "chal", "text")
    repo.save_writeup(writeup)
    grade = _grade("w1", "u1", "chal")
    repo.attach_grade("chal", "w1", grade)
    assert repo.writeups("chal", "u1")[0].grade == grade.model_dump(mode="json")
    assert repo.learning_profile("u1")["assessments"] == 1
    with pytest.raises(KeyError):
        repo.attach_grade("chal", "missing", _grade("missing", "u1", "chal"))

    repo.record_submission("u1", "chal", "foreign")
    assert repo.has_foreign_flag("u1", "chal")
    assert not repo.has_foreign_flag("u2", "chal")
    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(lambda _: repo.reserve_flag_attempt("u1", "chal", 10, 60), range(32)))

    assert sum(results) == 10


def test_dynamo_reservation_is_atomic_under_concurrent_initial_requests():
    workers = 32
    table = FakeTable(initial_read_barrier=threading.Barrier(workers))
    repo = DynamoRepo(table)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda _: repo.reserve_flag_attempt("u1", "chal", 10, 60), range(workers)))

    assert sum(results) == 10
    rate_item = table.items[("RATE#chal#u1", "WINDOW")]
    assert len(rate_item["attempts"]) == 10
    assert rate_item["version"] == 10


def test_dynamo_reservation_keeps_the_exact_sixty_second_boundary(monkeypatch):
    now_ns = 1_000_000_000_000
    table = FakeTable()
    table.items[("RATE#chal#u1", "WINDOW")] = {
        "pk": "RATE#chal#u1",
        "sk": "WINDOW",
        "attempts": [now_ns - 60_000_000_000],
        "version": 1,
    }
    repo = DynamoRepo(table)
    monkeypatch.setattr("flagloop.portal.repo.time.time_ns", lambda: now_ns)

    assert not repo.reserve_flag_attempt("u1", "chal", 1, 60)

    monkeypatch.setattr("flagloop.portal.repo.time.time_ns", lambda: now_ns + 1)
    assert repo.reserve_flag_attempt("u1", "chal", 1, 60)


def test_dynamo_hints_unlock_in_order_and_count_total_unlocks():
    repo = DynamoRepo(FakeTable())

    assert not repo.unlock_hint("u1", "chal", 2)
    assert repo.unlock_hint("u1", "chal", 1)
    assert not repo.unlock_hint("u1", "chal", 1)
    assert repo.unlock_hint("u1", "chal", 2)
    assert repo.hints_unlocked("u1", "chal") == 2
    assert repo.hint_unlock_count("chal") == 2


def test_memory_repo_reservation_uses_exact_sixty_second_boundary(monkeypatch):
    now_ns = 1_000_000_000_000
    repo = MemoryRepo()
    monkeypatch.setattr("flagloop.portal.repo.time.time_ns", lambda: now_ns - 60_000_000_000)
    assert repo.reserve_flag_attempt("u1", "chal", 1, 60)

    monkeypatch.setattr("flagloop.portal.repo.time.time_ns", lambda: now_ns)
    assert not repo.reserve_flag_attempt("u1", "chal", 1, 60)

    monkeypatch.setattr("flagloop.portal.repo.time.time_ns", lambda: now_ns + 1)
    assert repo.reserve_flag_attempt("u1", "chal", 1, 60)



def test_dynamo_give_up_is_per_user_and_counted_once():
    repo = DynamoRepo(FakeTable())
    assert not repo.has_given_up("u1", "chal")
    repo.give_up("u1", "chal")
    repo.give_up("u1", "chal")
    repo.give_up("u2", "chal")
    assert repo.has_given_up("u1", "chal") and not repo.has_given_up("u1", "other")
    assert repo.give_up_count("chal") == 2


def test_dynamo_writeup_dates_and_submission_log_survive_decimals():
    from decimal import Decimal

    table = FakeTable()
    repo = DynamoRepo(table)
    repo.save_writeup(Writeup("w1", "u1", "chal", "t", wishes="more", created_at=1_800_000_000, has_solve=True))
    table.items[("WRITEUPS#chal", "WRITEUP#w1")]["created_at"] = Decimal("1800000000")
    stored = repo.writeups("chal", "u1")[0]
    assert (stored.wishes, stored.created_at, stored.has_solve) == ("more", 1_800_000_000, True)
    json.dumps(stored.created_at)  # plain int, not Decimal

    repo.record_submission("u1", "chal", "solved")
    [(seconds, result)] = repo.submission_log("u1", "chal")
    assert isinstance(seconds, int) and result == "solved" and repo.submission_log("u2", "chal") == []
