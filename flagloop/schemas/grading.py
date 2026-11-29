"""Writeup grading (PROJECT.md §7.6, §9)."""

from typing import Annotated, Any

from pydantic import Field, field_validator, model_validator

from flagloop.schemas.base import Strict

CRITERIA = ("root_cause", "exploitation", "impact", "mitigation", "clarity")
CORRECT_MITIGATION_MIN = 3

Score = Annotated[int, Field(ge=0, le=4)]


class Scores(Strict):
    root_cause: Score
    exploitation: Score
    impact: Score
    mitigation: Score
    clarity: Score


class CriterionFeedback(Strict):
    """One short paragraph per criterion, in this order (§9)."""

    root_cause: str
    exploitation: str
    impact: str
    mitigation: str
    clarity: str


class RubricAssessment(Strict):
    """What the grader LLM returns. Everything else in Grade is set server-side."""

    scores: Scores
    feedback: CriterionFeedback
    misconceptions: list[str] = []
    unintended_solution: str | None = None
    suspected_injection: bool = False

    @field_validator("scores", mode="before")
    @classmethod
    def clamp_scores(cls, value: Any) -> Any:
        # AGENTS.md security rule 5: clamp LLM scores server-side to 0–4.
        if isinstance(value, dict):
            return {k: max(0, min(4, int(v))) if isinstance(v, (int, float)) else v for k, v in value.items()}
        return value


class Grade(Strict):
    """grade.json (§7.6)."""

    writeup_id: str
    user: str
    challenge_id: str
    solved: bool  # from the portal's flag check, never from the writeup
    foreign_flag: bool  # from the portal's flag check, never from the writeup
    scores: Scores
    mitigation_correct: bool  # server-side: scores.mitigation >= 3
    feedback: CriterionFeedback
    misconceptions: list[str]
    unintended_solution: str | None
    suspected_injection: bool

    @model_validator(mode="after")
    def mitigation_flag_matches_score(self) -> "Grade":
        if self.mitigation_correct != (self.scores.mitigation >= CORRECT_MITIGATION_MIN):
            raise ValueError("mitigation_correct must equal scores.mitigation >= 3")
        return self
