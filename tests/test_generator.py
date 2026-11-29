"""Generator output from the real template passes the static validator checks (no LLM, no Docker)."""

import pytest

from flagloop.generator.generate import (
    TEMPLATES, ChallengeDraft, DraftFile, choose, load_template, pick_template, write_challenge,
)
from flagloop.schemas import Meta, Recommendation
from flagloop.storage import LocalStore
from flagloop.validator import checks
from tests.conftest import doc_example


def draft(files=None) -> ChallengeDraft:
    tdir = TEMPLATES / "web-sqli-flask"
    return ChallengeDraft(
        slug="sqli-bookstore", name="Bookstore Search", scenario="A bookstore search page.", goal="Read the admin notes.",
        learning_objectives=["Exploit UNION-based SQL injection"], intended_solution="UNION SELECT on notes.",
        twists=["Filter only removes lowercase 'union'"], est_minutes=30,
        files=files or [DraftFile(path="app.py", content=(tdir / "app.py").read_text())],
        solve_py=(tdir / "solve.py").read_text(),
    )


def test_pick_template():
    assert pick_template("web", "sqli") == "web-sqli-flask"
    assert pick_template("crypto", "cbc-padding-oracle") == "crypto-cbc-padding-oracle"
    # Unknown class → substitute a template from the same category (keeps make day working).
    assert pick_template("web", "nonexistent") in {"web-sqli-flask"}
    with pytest.raises(LookupError):
        pick_template("nonsense-category", "x")


def test_written_challenge_passes_v1_and_v5(tmp_path):
    store = LocalStore(tmp_path)
    meta = Meta.model_validate(doc_example("7.5"))
    write_challenge(store, load_template("web-sqli-flask"), draft(), meta, "http://localhost/x")
    challenge_dir = tmp_path / "challenges" / "generated" / meta.id
    assert checks.v1_static(challenge_dir).passed
    assert checks.v5_leak(challenge_dir, marker="f3a9c0d2b7e14a6f8c5d2e1b0a9f7c6d").passed


def test_modified_middleware_fails_v1(tmp_path):
    store = LocalStore(tmp_path)
    meta = Meta.model_validate(doc_example("7.5"))
    write_challenge(store, load_template("web-sqli-flask"), draft(), meta, "http://localhost/x")
    middleware = tmp_path / "challenges" / "generated" / meta.id / "src" / "flag_middleware.py"
    middleware.write_text(middleware.read_text() + "\n# tampered\n")
    result = checks.v1_static(middleware.parents[1])
    assert not result.passed and "modified" in result.detail


def test_llm_cannot_write_fixed_files(tmp_path):
    meta = Meta.model_validate(doc_example("7.5"))
    with pytest.raises(ValueError, match="non-editable"):
        write_challenge(LocalStore(tmp_path), load_template("web-sqli-flask"),
                        draft([DraftFile(path="Dockerfile", content="FROM evil")]), meta, "http://x")


@pytest.mark.parametrize("category,vuln_class,previous,delta,expected", [
    ("web", "sqli", 1, 1, ("web-sqli-flask", 2, False)),  # inside the band
    ("web", "sqli", 2, 1, ("crypto-cbc-padding-oracle", 3, True)),  # SQLi tops out at 2 → harder topic
    ("crypto", "cbc-padding-oracle", 3, -1, ("web-sqli-flask", 2, True)),  # oracle starts at 3 → gentler topic
    ("crypto", "cbc-padding-oracle", 4, 1, ("crypto-cbc-padding-oracle", 4, False)),  # top of the ladder
    ("web", "sqli", 1, -1, ("web-sqli-flask", 1, False)),  # bottom of the ladder
    ("crypto", "cbc-padding-oracle", 4, 0, ("crypto-cbc-padding-oracle", 4, False)),  # no change
    ("web", "sqli", None, 1, ("web-sqli-flask", 2, False)),  # no previous: base 2 + delta, clamped
    ("crypto", "", None, 0, ("crypto-cbc-padding-oracle", 3, False)),  # day 1: base 2 clamped to the band
])
def test_difficulty_ladder(category, vuln_class, previous, delta, expected):
    rec = Recommendation(difficulty_delta=delta, next_mode="break", vuln_class=vuln_class)
    assert choose(category, rec, previous) == expected
