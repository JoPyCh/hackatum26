"""Daily report (PROJECT.md §7.7): grader → adapter → generator."""

from datetime import date as Date
from typing import Annotated, Literal

from pydantic import Field

from flagloop.schemas.base import Strict

Avg = Annotated[float, Field(ge=0, le=4)]
Count = Annotated[int, Field(ge=0)]


class RubricAvg(Strict):
    root_cause: Avg
    exploitation: Avg
    impact: Avg
    mitigation: Avg
    clarity: Avg


class Recommendation(Strict):
    """Written by the adapter (§10)."""

    difficulty_delta: int = Field(ge=-1, le=1)
    next_mode: Literal["break", "fix"]
    vuln_class: str  # class of the last challenge or the topic of the week; "" = generator picks (day 1)
    free_hint: bool = False
    focus: list[str] = []
    notes: str = ""


class DailyReport(Strict):
    date: Date
    challenge_id: str
    participants: Count
    flags_generated: Count
    flag_actors: Count
    solves: Count
    solve_rate: float = Field(ge=0, le=1)
    median_minutes_to_solve: float | None
    hints_unlocked: Count
    writeups: Count
    writeups_with_flag: Count
    writeups_with_correct_mitigation: Count
    foreign_flags: Count
    rubric_avg: RubricAvg
    misconceptions: list[str]
    unintended_solutions: list[str]
    suspected_injections: Count
    recommendation: Recommendation | None = None  # None until the adapter has run
