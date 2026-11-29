"""The examples in wiki/PROJECT.md §7 must validate against the schemas (keeps docs and code in sync)."""

import copy

import pytest
from pydantic import ValidationError

from flagloop.schemas import ChallengeYml, DailyReport, Grade, Meta, RubricAssessment, parse_job
from tests.conftest import doc_example


def test_challenge_yml_example():
    ChallengeYml.model_validate(doc_example("7.4"))


def test_meta_example():
    Meta.model_validate(doc_example("7.5"))


def test_grade_example():
    Grade.model_validate(doc_example("7.6"))


def test_daily_report_example():
    DailyReport.model_validate(doc_example("7.7"))


def test_unknown_fields_are_rejected():
    data = doc_example("7.5")
    data["surprise"] = 1
    with pytest.raises(ValidationError):
        Meta.model_validate(data)


def test_grade_mitigation_correct_must_match_score():
    data = copy.deepcopy(doc_example("7.6"))
    data["mitigation_correct"] = True  # score is 1
    with pytest.raises(ValidationError):
        Grade.model_validate(data)


def test_grade_rejects_out_of_range_scores():
    data = copy.deepcopy(doc_example("7.6"))
    data["scores"]["clarity"] = 5
    with pytest.raises(ValidationError):
        Grade.model_validate(data)


def test_llm_assessment_scores_are_clamped():
    data = doc_example("7.6")
    raw = {"scores": {**data["scores"], "impact": 9, "clarity": -2}, "feedback": data["feedback"]}
    assessment = RubricAssessment.model_validate(raw)
    assert assessment.scores.impact == 4
    assert assessment.scores.clarity == 0


def test_parse_job():
    assert parse_job('{"type": "deploy", "challenge_id": "2026-11-28-x"}').type == "deploy"
    with pytest.raises(ValidationError):
        parse_job('{"type": "validate", "challenge_id": "x", "attempt": 4}')
