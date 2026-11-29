"""Grader handler integration with storage and the portal index; no AWS/LLM calls."""

import json

import flagloop.grader.handler as grader_handler
from flagloop.grader.grade import finalize_grade
from flagloop.schemas import Meta, RubricAssessment
from tests.conftest import doc_example


class FakeStore:
    def __init__(self, meta: Meta) -> None:
        self.meta = meta
        self.writes: dict[str, str] = {}

    def read_text(self, key: str) -> str:
        if key.endswith("/meta.json"):
            return self.meta.model_dump_json()
        if key.endswith("/w_000000000001.md"):
            return "Root cause, exploit, and mitigation."
        raise AssertionError(f"unexpected read: {key}")

    def write_text(self, key: str, text: str) -> None:
        self.writes[key] = text


class FakeRepo:
    def __init__(self) -> None:
        self.attached: tuple[str, str, object] | None = None

    def attach_grade(self, challenge_id: str, writeup_id: str, grade: object) -> None:
        self.attached = (challenge_id, writeup_id, grade)


def test_handler_persists_grade_to_store_and_portal_repo(monkeypatch):
    meta = Meta.model_validate(doc_example("7.5"))
    store, repo = FakeStore(meta), FakeRepo()
    assessment = RubricAssessment(
        scores={"root_cause": 3, "exploitation": 3, "impact": 2, "mitigation": 3, "clarity": 3},
        feedback={criterion: "clear" for criterion in (
            "root_cause", "exploitation", "impact", "mitigation", "clarity"
        )},
        suspected_injection=True,
    )
    writeup_id = "w_000000000001"
    expected = finalize_grade(assessment, writeup_id, "u1", meta.id, solved=False, foreign_flag=False)
    monkeypatch.setattr(grader_handler, "default_store", lambda: store)
    monkeypatch.setattr(grader_handler, "grade_writeup", lambda *args: expected)
    monkeypatch.setattr(grader_handler.DynamoRepo, "from_env", classmethod(lambda cls: repo))

    result = grader_handler.handler({
        "writeup_id": writeup_id,
        "challenge_id": meta.id,
        "user": "u1",
        "solved": False,
        "foreign_flag": False,
    }, None)

    grade_key = f"grades/{meta.id}/{writeup_id}.json"
    assert result == {"writeup_id": writeup_id, "suspected_injection": True}
    assert json.loads(store.writes[grade_key]) == expected.model_dump(mode="json")
    assert repo.attached == (meta.id, writeup_id, expected)
