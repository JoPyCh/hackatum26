"""SQS job messages: generator/portal (Lambda) → worker (EC2)."""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from flagloop.schemas.base import Strict


class ValidateJob(Strict):
    type: Literal["validate"] = "validate"
    challenge_id: str
    attempt: int = Field(ge=1, le=3)


class DeployJob(Strict):
    type: Literal["deploy"] = "deploy"
    challenge_id: str


class ControlJob(Strict):
    """Tutor task control (dashboard): stop / start / restart a deployed challenge."""

    type: Literal["control"] = "control"
    challenge_id: str
    action: Literal["start", "stop", "restart"]


Job = Annotated[ValidateJob | DeployJob | ControlJob, Field(discriminator="type")]
_job_adapter: TypeAdapter[Job] = TypeAdapter(Job)


def parse_job(raw: str) -> ValidateJob | DeployJob | ControlJob:
    return _job_adapter.validate_json(raw)
