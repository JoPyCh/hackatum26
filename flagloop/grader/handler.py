"""Grader Lambda (async, one writeup per invocation)."""

from pydantic import Field

from flagloop.grader.grade import grade_writeup
from flagloop.portal.repo import DynamoRepo
from flagloop.schemas import Meta
from flagloop.schemas.base import Strict
from flagloop.schemas.challenge import CHALLENGE_ID_PATTERN
from flagloop.storage import default_store


class GradeJob(Strict):
    """Portal-to-grader event. Solved state is supplied only by the portal."""

    writeup_id: str = Field(pattern=r"^w_[0-9a-f]{12}$")
    challenge_id: str = Field(pattern=CHALLENGE_ID_PATTERN, max_length=64)
    user: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    solved: bool
    foreign_flag: bool


def handler(event: dict, context: object) -> dict:
    """event: {"writeup_id", "challenge_id", "user", "solved", "foreign_flag"} — solved/foreign from the portal."""
    job = GradeJob.model_validate(event)
    store = default_store()
    cid, wid = job.challenge_id, job.writeup_id
    meta = Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
    writeup = store.read_text(f"writeups/{cid}/{wid}.md")
    grade = grade_writeup(meta, writeup, wid, job.user, job.solved, job.foreign_flag)
    store.write_text(f"grades/{cid}/{wid}.json", grade.model_dump_json(indent=2))
    DynamoRepo.from_env().attach_grade(cid, wid, grade)
    return {"writeup_id": wid, "suspected_injection": grade.suspected_injection}
