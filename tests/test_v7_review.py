"""V7 LLM review (PROJECT.md §8): catch an unintended, more serious vulnerability. No network."""

import pytest

from flagloop import llm
from flagloop.generator.generate import TEMPLATES, ChallengeDraft, DraftFile, load_template, write_challenge
from flagloop.schemas import Meta
from flagloop.storage import LocalStore
from flagloop.validator import checks
from flagloop.validator.checks import ReviewFinding
from tests.conftest import doc_example

TDIR = TEMPLATES / "web-sqli-flask"


def write_sqli_challenge(tmp_path):
    store = LocalStore(tmp_path)
    meta = Meta.model_validate(doc_example("7.5"))
    draft = ChallengeDraft(
        slug="sqli-bookstore", name="Bookstore Search", scenario="A bookstore search page.", goal="Read the admin notes.",
        learning_objectives=["Exploit UNION-based SQL injection"], intended_solution="UNION SELECT on notes.",
        twists=["Filter only removes lowercase 'union'"], est_minutes=30,
        files=[DraftFile(path="app.py", content=(TDIR / "app.py").read_text())],
        solve_py=(TDIR / "solve.py").read_text(),
    )
    write_challenge(store, load_template("web-sqli-flask"), draft, meta, "http://localhost/x")
    return tmp_path / "challenges" / "generated" / meta.id


def fake_structured(result, monkeypatch, raises=None):
    def fake(task, system, user, output, log=True):
        assert task == "review"
        # The app may legitimately import flag_middleware, but the middleware's own
        # source (DO NOT MODIFY, stdlib-only marker) must not be sent for review.
        assert "DO NOT MODIFY in generated challenges" not in user
        if raises:
            raise raises
        return result

    monkeypatch.setattr(llm, "structured", fake)


def test_clean_code_passes(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(ReviewFinding(unintended_vulnerability=False, severity="none"), monkeypatch)
    result = checks.v7_review(challenge_dir)
    assert result.passed


def test_unintended_high_severity_fails(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(
        ReviewFinding(unintended_vulnerability=True, severity="critical", vuln_class="rce",
                      description="os.system call with unsanitized input"),
        monkeypatch,
    )
    result = checks.v7_review(challenge_dir)
    assert not result.passed
    assert "rce" in result.detail


def test_low_severity_unintended_finding_passes(tmp_path, monkeypatch):
    """Not every secondary finding should block — only high/critical (§8 "more serious")."""
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(
        ReviewFinding(unintended_vulnerability=True, severity="low", vuln_class="info-disclosure",
                      description="verbose error page"),
        monkeypatch,
    )
    assert checks.v7_review(challenge_dir).passed


def test_refusal_fails_open(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(None, monkeypatch, raises=llm.RefusalError("all models refused task 'review'"))
    result = checks.v7_review(challenge_dir)
    assert result.passed and "SKIPPED" in result.detail


def test_static_kind_is_skipped(tmp_path):
    data = doc_example("7.5")
    data["kind"] = "static"
    meta = Meta.model_validate(data)
    challenge_dir = tmp_path / "challenges" / "generated" / meta.id
    (challenge_dir / "src").mkdir(parents=True)
    (challenge_dir / "meta.json").write_text(meta.model_dump_json())
    result = checks.v7_review(challenge_dir)
    assert result.passed and "SKIPPED" in result.detail


@pytest.mark.parametrize("reported", ["sqli", "SQL injection", "sql-injection", "CWE-89"])
def test_intended_class_reported_as_unintended_is_ignored(tmp_path, monkeypatch, reported):
    """Live run 2026-11-28: V7 rejected a draft for 'unintended high sqli' in a SQLi challenge."""
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(ReviewFinding(unintended_vulnerability=True, severity="high", vuln_class=reported,
                                  description="SQL injection through the 'q' parameter"), monkeypatch)
    result = checks.v7_review(challenge_dir)
    assert result.passed and "intended class" in result.detail


def test_other_class_still_fails_even_if_the_text_mentions_the_intended_cwe(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(ReviewFinding(unintended_vulnerability=True, severity="critical", vuln_class="rce",
                                  description="Unlike the intended CWE-89, render_template_string allows RCE"),
                    monkeypatch)
    assert not checks.v7_review(challenge_dir).passed


def test_review_prompt_names_the_intended_solution(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)
    seen = {}

    def fake(task, system, user, output, log=True):
        seen["user"] = user
        return ReviewFinding(unintended_vulnerability=False, severity="none")

    monkeypatch.setattr(llm, "structured", fake)
    checks.v7_review(challenge_dir)
    assert "SQL injection (sqli, CWE-89)" in seen["user"] and "Intended solution (expected" in seen["user"]


def test_intended_cwe_with_a_wrong_class_label_is_ignored(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)  # meta from §7.5; its CWE is the intended one
    cwe = Meta.model_validate(doc_example("7.5")).cwe
    fake_structured(
        ReviewFinding(unintended_vulnerability=True, severity="high", vuln_class="rce", cwe=cwe,
                      description="string interpolation to construct SQL queries"),
        monkeypatch,
    )
    assert checks.v7_review(challenge_dir).passed


def test_other_cwe_still_fails(tmp_path, monkeypatch):
    challenge_dir = write_sqli_challenge(tmp_path)
    fake_structured(
        ReviewFinding(unintended_vulnerability=True, severity="critical", vuln_class="rce", cwe="CWE-78",
                      description="os.system with the search term"),
        monkeypatch,
    )
    assert not checks.v7_review(challenge_dir).passed
