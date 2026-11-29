"""Task sheet + code handout: what reaches students per tier (wiki/how-it-works.md)."""

import ast
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from flagloop.generator import handout
from flagloop.generator.generate import TEMPLATES, load_template, materialize_from_template
from flagloop.schemas import Meta, TaskSheet
from flagloop.storage import LocalStore
from flagloop.validator import checks

SQLI, ORACLE = "web-sqli-flask", "crypto-cbc-padding-oracle"


@pytest.mark.parametrize("template_id, difficulty, tier", [
    (SQLI, 1, "easy"), (SQLI, 2, "hard"),
    (ORACLE, 3, "easy"), (ORACLE, 4, "medium"), (ORACLE, 5, "hard"),
])
def test_tier_is_relative_to_the_template(template_id, difficulty, tier):
    assert handout.tier_for(load_template(template_id), difficulty) == tier


def test_tier_falls_back_to_the_difficulty_band():
    band = {"difficulty": [2, 4]}
    assert [handout.tier_for(band, d) for d in (2, 3, 4)] == ["easy", "medium", "hard"]


@pytest.mark.parametrize("template_id", [SQLI, ORACLE])
def test_handout_code_has_no_flag_handling_comments_or_docstrings(template_id):
    source = (TEMPLATES / template_id / "app.py").read_text()
    clean = handout.sanitize_source(source)
    ast.parse(clean)
    assert not any(token in clean for token in handout.FLAG_TOKENS)
    assert '"""Template' not in clean and "INTENTIONALLY VULNERABLE" not in clean
    comments = [line.strip() for line in clean.splitlines() if line.strip().startswith("#") or "  # " in line]
    assert comments and all(handout.OMITTED in line for line in comments)  # only our own notes
    assert "@app.get(\"/\")" in clean  # the logic students should read is still there


def test_sanitizer_keeps_hash_signs_inside_strings_and_valid_bodies():
    code = 'import os\nURL = "http://x/#anchor"  # comment\ndef f():\n    return os.environ["FLAG_MARKER"]\n'
    clean = handout.sanitize_source(code)
    assert 'URL = "http://x/#anchor"' in clean and "# comment" not in clean
    assert "    ...  # " in clean  # the only statement of f() was replaced, f() stays valid


def sheet(tier, scenario="A bookstore <script>alert(1)</script> search.") -> Meta:
    return Meta(
        id="2026-11-29-bookstore-search", day=1, date=date(2026, 11, 29), mode="break", category="web", kind="service",
        template_id=SQLI, vuln_class="sqli", cwe="CWE-89", difficulty=1, est_minutes=25,
        learning_objectives=["Spot SQL injection"], rationale="r", intended_solution="s",
        generation={"model": "m", "attempts": 1, "created_at": "2026-11-29T06:00:00Z"}, tier=tier,
        task=TaskSheet(scenario=scenario, goal="Read the admin's note.", buzzwords=["SQL injection", "SQLite"],
                       flag_location="In the notes table.",
                       example_tables=[{"title": "notes", "columns": ["content", "owner"],
                                        "rows": [["flagloop{…}", "admin"]]}]),
    )


def render(tier):
    return handout.render_task_html(sheet(tier), "Bookstore", "SQL injection", {"app.py": "print('<b>')\n"})


def test_easy_shows_everything():
    html = render("easy")
    for text in ("Scenario", "Your goal", "Research these", "You will learn", "Where the flag is",
                 "SQL injection (CWE-89)", "Difficulty 1/5", "Rules", "Download code.zip"):
        assert text in html, text


def test_medium_names_the_class_but_gives_no_buzzwords_or_learning_goals():
    html = render("medium")
    assert "SQL injection (CWE-89)" in html and "Scenario" in html and "Where the flag is" in html
    assert "Research these" not in html and "You will learn" not in html


def test_hard_gives_goal_rules_and_code_only():
    html = render("hard")
    assert "Your goal" in html and "Rules" in html and "Download code.zip" in html
    for hidden in ("Scenario", "SQL injection", "Research these", "You will learn", "Where the flag is"):
        assert hidden not in html, hidden


def test_task_sheet_escapes_llm_text_and_code():
    html = render("easy")
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "print(&#39;&lt;b&gt;&#39;)" in html


def test_description_follows_the_tier():
    assert handout.describe(sheet("easy"), "SQL injection").count("\n\n") == 2
    assert "Vulnerability class" in handout.describe(sheet("medium"), "SQL injection")
    assert handout.describe(sheet("hard"), "SQL injection") == "Goal: Read the admin's note."


def written(tmp_path, template_id):
    store = LocalStore(tmp_path)
    cid = materialize_from_template(store, template_id, date(2026, 11, 29))
    return tmp_path / "challenges" / "generated" / cid


def test_written_handout_has_task_sheet_and_clean_code_only(tmp_path):
    d = written(tmp_path, SQLI)  # fallback difficulty 2 → hard
    assert sorted(p.name for p in (d / "dist").iterdir()) == ["app.py", "requirements.txt", "task.html"]
    meta = Meta.model_validate_json((d / "meta.json").read_text())
    yml = yaml.safe_load((d / "challenge.yml").read_text())
    assert meta.tier == "hard" and len(yml["hints"]) == 1  # hard: only the essential lines
    assert yml["description"] == f"Goal: {meta.task.goal}"
    assert checks.v1_static(d).passed


def test_medium_challenge_keeps_hints(tmp_path):
    d = written(tmp_path, ORACLE)  # fallback difficulty 4 → medium
    yml = yaml.safe_load((d / "challenge.yml").read_text())
    assert Meta.model_validate_json((d / "meta.json").read_text()).tier == "medium" and yml["hints"]
    assert checks.v1_static(d).passed


def test_v1_rejects_spoilers_in_student_texts(tmp_path):
    d = written(tmp_path, SQLI)
    meta = json.loads((d / "meta.json").read_text())
    meta["task"]["buzzwords"] = ["SQL injection", "UNION SELECT"]
    (d / "meta.json").write_text(json.dumps(meta))
    result = checks.v1_static(d)
    assert not result.passed and "buzzwords: 'union'" in result.detail


def test_v1_rejects_flag_handling_in_the_handout(tmp_path):
    d = written(tmp_path, SQLI)
    (d / "dist" / "app.py").write_text("import os\nprint(os.environ['FLAG_MARKER'])\n")
    result = checks.v1_static(d)
    assert not result.passed and "FLAG_MARKER" in result.detail


def test_v1_accepts_challenges_from_before_task_sheets(tmp_path):
    d = written(tmp_path, SQLI)
    meta = json.loads((d / "meta.json").read_text())
    meta.pop("task"), meta.pop("tier")
    (d / "meta.json").write_text(json.dumps(meta))
    (d / "dist" / "task.html").unlink()
    assert checks.v1_static(d).passed


def test_spoilers_match_whole_words_and_flag_shaped_strings():
    texts = {"scenario": "A reunion of book lovers.", "goal": "Use UNION to read it.",
             "flag_location": "It looks like flagloop{example_flag}."}
    hits = handout.spoilers_in(texts, ["union"])
    assert hits == ["goal: 'union'", "flag_location: flag-shaped string (write flagloop{…})"]


@pytest.mark.parametrize("template_id, text", [
    (SQLI, "Matching the column count of a combined query"),
    (ORACLE, "HTTP status codes as side channel"),
    (ORACLE, "invalid padding → 400"),
])
def test_paraphrased_solution_steps_seen_live_are_spoilers(template_id, text):
    """Texts the generator wrote in the live run of 2026-11-28 that described the exploit without the keyword."""
    assert handout.spoilers_in({"buzzwords": text}, load_template(template_id)["spoilers"])


@pytest.mark.parametrize("template_id, expected", [
    (SQLI, ['return q.replace("union", "")', "rows = db.execute("]),
    (ORACLE, ["return unpad(plain, BLOCK)", 'return "Invalid session.", 400']),
])
def test_last_hint_quotes_the_essential_lines_with_the_numbers_students_see(tmp_path, template_id, expected):
    store = LocalStore(tmp_path)
    cid = materialize_from_template(store, template_id, today=date(2026, 11, 29))
    yml = yaml.safe_load(store.read_text(f"challenges/{cid}/challenge.yml"))
    handed_out = store.read_text(f"challenges/{cid}/dist/app.py").splitlines()
    last = yml["hints"][-1]["content"].splitlines()
    assert last[0] == "These lines of app.py are essential for the exploit:"
    for row in last[1:]:
        number, code = row.removeprefix("line ").split(": ", 1)
        assert handed_out[int(number) - 1].strip() == code
    for start in expected:
        assert any(row.split(": ", 1)[1].startswith(start) for row in last[1:]), start


def test_essential_lines_reports_lines_that_are_not_in_the_code():
    code = "a = 1\nquery = f\"SELECT x FROM t WHERE y = '{y}'\"\nrows = db.execute(query)\n"
    patterns = load_template(SQLI)["key_patterns"]
    found, missing = handout.essential_lines(code, ["rows = db.execute(query)  # runs it", "nope()"], patterns)
    assert found == [(2, code.splitlines()[1]), (3, "rows = db.execute(query)")]
    assert missing == ["nope()"]
