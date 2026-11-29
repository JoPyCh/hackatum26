import argparse

from flagloop.cli import cmd_grade
from flagloop.grader.grade import finalize_grade
from flagloop.schemas import Meta, RubricAssessment
from flagloop.storage import LocalStore
from tests.conftest import doc_example


def test_grade_command_builds_a_daily_report_from_stored_grades(tmp_path, monkeypatch, capsys):
    store = LocalStore(tmp_path)
    meta = Meta.model_validate(doc_example("7.5"))
    store.write_text(f"challenges/{meta.id}/meta.json", meta.model_dump_json())
    assessment = RubricAssessment(
        scores={"root_cause": 3, "exploitation": 3, "impact": 2, "mitigation": 4, "clarity": 3},
        feedback={criterion: "Feedback" for criterion in (
            "root_cause", "exploitation", "impact", "mitigation", "clarity"
        )},
    )
    grade = finalize_grade(assessment, "w_1", "u1", meta.id, solved=True, foreign_flag=False)
    store.write_text(f"grades/{meta.id}/w_1.json", grade.model_dump_json())
    monkeypatch.setenv("FLAGLOOP_STORE", str(tmp_path))

    cmd_grade(argparse.Namespace(date=meta.date.isoformat()))

    report = store.read_text(f"reports/{meta.id}.json")
    assert '"writeups": 1' in report
    assert '"vuln_class"' in report
    assert f"reports/{meta.id}.json" in capsys.readouterr().out
