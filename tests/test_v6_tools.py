"""V6-L1 (PROJECT.md §8): parsing of ffuf/sqlmap output and the decision rules. No Docker, no network."""

import json
import re
from pathlib import Path

from flagloop.schemas import Meta
from flagloop.validator import tools
from tests.conftest import doc_example

SQLMAP_OUT = """[13:33:00] [INFO] GET parameter 'sort' is 'Generic UNION query (NULL) - 1 to 10 columns' injectable
sqlmap identified the following injection point(s) with a total of 52 HTTP(s) requests:
---
Parameter: sort (GET)
    Type: UNION query
    Title: Generic UNION query (NULL) - 2 columns
---
"""


def meta(**update) -> Meta:
    return Meta.model_validate(doc_example("7.5") | update)


def test_parsers():
    lines = [json.dumps({"url": "http://chal-x:5000/backup", "status": 200}), "not json",
             json.dumps({"url": "http://chal-x:5000/backup", "status": 200})]
    assert tools.ffuf_paths("\n".join(lines)) == ["/backup"]
    assert tools.sqlmap_params(SQLMAP_OUT) == [("sort", "GET")]
    assert tools.sqlmap_params("all tested parameters do not appear to be injectable") == []


def test_declared_routes(tmp_path: Path):
    (tmp_path / "app.py").write_text('@app.get("/")\n@app.route("/book/<int:id>")\n@app.post(\'/login\')\n')
    routes = tools.declared_routes(tmp_path)
    assert [r.pattern for r in routes if r.match("/book/7")] and not any(r.match("/book/7/x") for r in routes)
    assert any(r.match("/login") for r in routes) and not any(r.match("/backup") for r in routes)


def test_ffuf_flags_undeclared_and_flag_paths(monkeypatch):
    bodies = {"/notes": "Remember: flagloop{abcdef0123456789}", "/backup": "dump", "/login": "form"}
    monkeypatch.setattr(tools.requests, "get", lambda url, timeout: type("R", (), {"text": bodies[url.split(":5000")[1]]}))
    routes = [re.compile(r"^/login/?$"), re.compile(r"^/notes/?$")]
    findings = tools.ffuf_findings(["/backup", "/login", "/notes"], routes, "http://10.0.0.2:5000")
    assert len(findings) == 2
    assert "/backup" in findings[0] and "no route" in findings[0]
    assert "/notes returns a flag" in findings[1]


def test_sqlmap_rules():
    solve = 'session.get(url, params={"q": payload})'
    sqli = meta(vuln_class="sqli", difficulty=2)
    assert tools.sqlmap_findings([("q", "GET")], sqli, solve) == []  # the intended injection point
    assert "doesn't use" in tools.sqlmap_findings([("sort", "GET")], sqli, solve)[0]  # a second one
    assert "too easy" in tools.sqlmap_findings([("q", "GET")], meta(vuln_class="sqli", difficulty=3), solve)[0]
    crypto = meta(vuln_class="cbc-padding-oracle", difficulty=3)
    assert "intended class is cbc-padding-oracle" in tools.sqlmap_findings([("q", "GET")], crypto, solve)[0]


def test_solve_uses():
    assert tools.solve_uses("q", 'params={"q": p}') and tools.solve_uses("q", "f'{base}/?q=' + p")
    assert tools.solve_uses("user", "data={'user': u}") and not tools.solve_uses("q", "query = 1")


def test_fails_open_without_image_or_on_timeout(tmp_path, monkeypatch):
    m = meta(vuln_class="sqli", difficulty=2)
    monkeypatch.setattr(tools, "image_available", lambda: False)
    assert tools.v6_l1(tmp_path, m, "chal-x", 5000, "http://x", "r1").detail.startswith("SKIPPED")

    (tmp_path / "src").mkdir()
    (tmp_path / "solve.py").write_text("")
    monkeypatch.setattr(tools, "image_available", lambda: True)
    monkeypatch.setattr(tools, "_tool", lambda name, command, seconds: (None, f"{command[0]} timed out"))
    result = tools.v6_l1(tmp_path, m, "chal-x", 5000, "http://x", "r1")
    assert result.passed and "ffuf timed out" in result.detail and "sqlmap timed out" in result.detail


def test_findings_fail(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text('@app.get("/")\n')
    (tmp_path / "solve.py").write_text('params={"q": p}')
    monkeypatch.setattr(tools, "image_available", lambda: True)
    monkeypatch.setattr(tools, "_tool", lambda name, command, seconds: (SQLMAP_OUT if name.startswith("sqlmap") else "", ""))
    result = tools.v6_l1(tmp_path, meta(vuln_class="sqli", difficulty=2), "chal-x", 5000, "http://x", "r1")
    assert not result.passed and "'sort'" in result.detail


def test_nonzero_exit_is_skipped_not_clean(monkeypatch):
    import subprocess

    monkeypatch.setattr(tools, "run", lambda spec, timeout: subprocess.CompletedProcess([], 125, b"", b"no such image"))
    monkeypatch.setattr(tools, "stop", lambda name: None)
    out, why = tools._tool("ffuf-r1", ["ffuf"], 5)
    assert out is None and "ffuf failed (rc 125)" in why and "no such image" in why
