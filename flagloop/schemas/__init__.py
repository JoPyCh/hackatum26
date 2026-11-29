"""Contract between track A and track B (PROJECT.md §7).

Change only with the OK of both humans, and update the examples in
wiki/PROJECT.md together with the models: tests/test_schemas.py validates them.
"""

from flagloop.schemas.challenge import (
    ChallengeStatus, ChallengeYml, CheckResult, ExampleTable, Meta, TaskSheet, Tier, ValidationResult,
)
from flagloop.schemas.grading import CRITERIA, Grade, RubricAssessment, Scores
from flagloop.schemas.jobs import ControlJob, DeployJob, Job, ValidateJob, parse_job
from flagloop.schemas.report import DailyReport, Recommendation, RubricAvg

__all__ = [
    "CRITERIA",
    "ChallengeStatus",
    "ChallengeYml",
    "CheckResult",
    "DailyReport",
    "ControlJob",
    "DeployJob",
    "Grade",
    "Job",
    "ExampleTable",
    "Meta",
    "TaskSheet",
    "Tier",
    "Recommendation",
    "RubricAssessment",
    "RubricAvg",
    "Scores",
    "ValidateJob",
    "ValidationResult",
    "parse_job",
]
