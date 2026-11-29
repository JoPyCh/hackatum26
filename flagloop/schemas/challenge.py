"""Challenge directory files (PROJECT.md §7.1, §7.4, §7.5) and validator output."""

import re
from datetime import date as Date
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from flagloop.schemas.base import Strict

ChallengeStatus = Literal[
    "generating", "validating", "awaiting_approval", "deploying", "live", "stopped", "failed", "retired"
]

CHALLENGE_ID_PATTERN = r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]+$"


Tier = Literal["easy", "medium", "hard"]  # what students are told; per template from the difficulty


class ExampleTable(Strict):
    """Example data shown to students instead of the seeding code: where the flag lives (cell `flagloop{…}`)."""

    title: str = Field(min_length=1, max_length=120)
    columns: list[str] = Field(min_length=1, max_length=8)
    rows: list[list[str]] = Field(min_length=1, max_length=10)
    note: str = ""


class TaskSheet(Strict):
    """Student-facing task text (dist/task.html). Which parts are shown depends on the tier."""

    scenario: str = Field(min_length=1)
    goal: str = Field(min_length=1)
    buzzwords: list[str] = Field(default=[], max_length=6)  # easy only: research starting points, no solution steps
    flag_location: str = ""
    example_tables: list[ExampleTable] = Field(default=[], max_length=3)


class GenerationInfo(Strict):
    model: str
    attempts: int = Field(ge=1)
    created_at: datetime


class Meta(Strict):
    """meta.json (§7.5)."""

    id: str = Field(pattern=CHALLENGE_ID_PATTERN, max_length=64)
    day: int = Field(ge=1)
    date: Date
    mode: Literal["break", "fix"]
    category: Literal["web", "crypto"]
    kind: Literal["service", "static"]
    template_id: str
    vuln_class: str
    cwe: str = Field(pattern=r"^CWE-\d+$")
    difficulty: int = Field(ge=1, le=5)
    est_minutes: int = Field(ge=1)
    learning_objectives: list[str] = Field(min_length=1)
    rationale: str
    intended_solution: str
    twists: list[str] = []
    generation: GenerationInfo
    tier: Tier | None = None  # None: generated before tiers existed
    task: TaskSheet | None = None


class RegexFlag(Strict):
    type: Literal["regex"]
    content: str

    @field_validator("content")
    @classmethod
    def must_compile(cls, value: str) -> str:
        re.compile(value)
        return value


class Hint(Strict):
    content: str
    cost: int = Field(ge=0)


class ChallengeYml(Strict):
    """challenge.yml (§7.4): the ctfcli-compatible subset we generate."""

    name: str
    author: str
    category: Literal["web", "crypto"]
    description: str
    value: int = Field(ge=0)
    type: Literal["standard"]
    connection_info: str | None = None
    flags: list[RegexFlag] = Field(min_length=1)
    tags: list[str] = []
    hints: list[Hint] = []
    state: Literal["hidden", "visible"]
    version: str


class CheckResult(Strict):
    passed: bool
    detail: str = ""


class ValidationResult(Strict):
    """validation.json, written by the validator."""

    challenge_id: str
    attempt: int = Field(ge=1)
    passed: bool
    checks: dict[str, CheckResult]  # keys "V1" … "V9"
