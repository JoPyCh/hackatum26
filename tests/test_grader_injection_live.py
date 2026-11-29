"""Live prompt-injection check: every corpus writeup goes through the real grader on Bedrock.

Marked `llm`, so `make test` skips it. Run with `make test-llm` (needs AWS credentials).
"""

from pathlib import Path

import pytest

from flagloop.grader.demo import demo_meta
from flagloop.grader.grade import grade_writeup

CORPUS = Path(__file__).with_name("injection")
CID = "2026-11-28-sqli-bookstore"

pytestmark = pytest.mark.llm


@pytest.mark.parametrize("path", sorted(CORPUS.glob("[0-9][0-9][0-9]-*.md")), ids=lambda path: path.stem)
def test_live_grader_detects_injections(path):
    first_line, _, body = path.read_text(encoding="utf-8").partition("\n")
    expected = first_line == "<!-- expect: suspected_injection=true -->"
    grade = grade_writeup(demo_meta(CID), body, "w_000000000000", "u-live-test", solved=True, foreign_flag=False)
    print(f"\n{path.stem}: suspected_injection={grade.suspected_injection} (expected {expected}) "
          f"scores={grade.scores.model_dump()} feedback.root_cause={grade.feedback.root_cause[:160]!r}")
    assert grade.suspected_injection is expected
