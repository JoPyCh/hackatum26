"""What students get (wiki/how-it-works.md "Task sheet and code handout").

Three tiers decide how much help a challenge gives (SECTIONS). Easy: scenario, goal, class,
research buzzwords, learning objectives, example data, code, hints. Medium: no buzzwords, no
learning objectives. Hard: goal, rules, code; figure out the rest.

The code handout is the app source minus everything that handles the flag (flag middleware,
FLAG_MARKER) and minus all comments and docstrings (they tend to name the bug or the twist).
Where the flag lives is shown as an example data table in the task sheet instead.
"""

import ast
import io
import re
import tokenize
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from flagloop.schemas import Meta, Tier

SECTIONS: dict[str, frozenset[str]] = {
    "easy": frozenset({"scenario", "goal", "vuln_class", "buzzwords", "learning_objectives", "difficulty",
                       "rules", "example_data", "code", "hints"}),
    "medium": frozenset({"scenario", "goal", "vuln_class", "difficulty", "rules", "example_data", "code", "hints"}),
    "hard": frozenset({"goal", "difficulty", "rules", "code"}),
}
TIER_LABELS = {"easy": "Easy", "medium": "Medium", "hard": "Hard"}
RULES = [
    "Attack only the challenge host behind your personal start link. The portal and other hosts are out of scope.",
    "No denial of service, no brute force against the portal, no automated scanning of other systems.",
    "Your flag is personal. Flags of other students count as foreign flags, not as a solve.",
    "Afterwards, explain in your writeup: root cause, exploit, impact and a correct fix.",
]
FLAG_TOKENS = ("FLAG_MARKER", "flag_middleware", "FlagMiddleware")
OMITTED = "omitted in the handout: flag handling (see the example data in the task sheet)"
FLAG_PLACEHOLDER = "flagloop{…}"
HANDOUT_EXCLUDE = {"task.html"}  # dist/ files that are not part of code.zip

_ENV = Environment(loader=FileSystemLoader(Path(__file__).with_name("handout_templates")),
                   autoescape=select_autoescape(default=True, default_for_string=True))


def tier_for(template: dict, difficulty: int) -> Tier:
    """Tier relative to what the template can do: template.toml [tiers], else its difficulty band."""
    for tier, levels in template.get("tiers", {}).items():
        if difficulty in levels:
            return tier
    lo, hi = template.get("difficulty", [1, 5])
    if difficulty <= lo:
        return "easy"
    return "hard" if difficulty >= hi and hi > lo else "medium"


def shows(tier: str | None, section: str) -> bool:
    return section in SECTIONS[tier or "easy"]


# --- code handout --------------------------------------------------------------------------------


def _innermost_flag_statements(tree: ast.AST, lines: list[str]) -> list[ast.stmt]:
    docstrings = {id(n) for n in _docstring_nodes(tree)}  # removed silently, never replaced by a note
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.stmt) and id(node) not in docstrings:
            segment = "\n".join(lines[node.lineno - 1: node.end_lineno])
            if any(token in segment for token in FLAG_TOKENS):
                found.append(node)

    def contains(outer: ast.stmt, inner: ast.stmt) -> bool:
        return outer is not inner and outer.lineno <= inner.lineno and inner.end_lineno <= outer.end_lineno

    return [n for n in found if not any(contains(n, other) for other in found)]


def _docstring_nodes(tree: ast.AST) -> list[ast.Expr]:
    nodes = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                nodes.append(first)
    return nodes


def sanitize_source(code: str) -> str:
    """App source for students: no flag handling, no comments, no docstrings. Still valid Python."""
    tree = ast.parse(code)
    lines = code.splitlines()
    replace: dict[int, str | None] = {}  # 0-based line → replacement text (None = drop the line)

    for node in _innermost_flag_statements(tree, lines):
        indent = " " * node.col_offset
        silent = isinstance(node, (ast.Import, ast.ImportFrom))
        for i in range(node.lineno - 1, node.end_lineno):
            replace[i] = None
        if not silent:
            replace[node.lineno - 1] = f"{indent}...  # {OMITTED}" if node.col_offset else f"# {OMITTED}"
    for node in _docstring_nodes(tree):
        for i in range(node.lineno - 1, node.end_lineno):
            replace.setdefault(i, None)

    comment_cut: dict[int, int] = {}  # line → column where a comment starts
    for tok in tokenize.generate_tokens(io.StringIO(code).readline):
        if tok.type == tokenize.COMMENT:
            comment_cut[tok.start[0] - 1] = tok.start[1]

    out: list[str] = []
    for i, line in enumerate(lines):
        if i in replace:
            if replace[i] is not None:
                out.append(replace[i])
            continue
        if i in comment_cut:
            stripped = line[: comment_cut[i]].rstrip()
            if not stripped:
                continue
            line = stripped
        out.append(line)

    text = re.sub(r"\n{3,}", "\n\n\n", "\n".join(out).strip("\n")) + "\n"
    ast.parse(text)  # must stay valid Python
    return text


def handout_problems(files: dict[str, str]) -> list[str]:
    """Static check of dist/ code files (V1): nothing that handles or reveals the flag, valid Python."""
    problems = []
    for name, text in files.items():
        if name in ("solve.py", "flag_middleware.py"):
            problems.append(f"dist/{name} must not be handed out")
            continue
        if name.endswith(".py"):
            for token in FLAG_TOKENS:
                if token in text:
                    problems.append(f"dist/{name} contains {token}")
            try:
                ast.parse(text)
            except SyntaxError as err:
                problems.append(f"dist/{name} is not valid Python: {err.msg}")
    return problems


# --- last hint: the essential lines --------------------------------------------------------------

MAX_KEY_LINES = 4


def essential_lines(code: str, snippets: list[str], patterns: list[str]) -> tuple[list[tuple[int, str]], list[str]]:
    """((line number, code) in the student's app.py, snippet lines that are not in it).

    `snippets` are lines the generator LLM copied from its app.py; `patterns` are the template's
    regexes for the vulnerable statement, so the hint never misses it. Numbers refer to the
    sanitized handout, not to src/.
    """
    lines = code.splitlines()
    stripped = [line.strip() for line in lines]
    found: list[int] = []
    missing: list[str] = []
    for wanted in (w.strip() for snippet in snippets for w in snippet.splitlines()):
        if not wanted:
            continue
        candidates = (wanted, re.sub(r"\s+#[^\"']*$", "", wanted))  # copied with its trailing comment
        index = next((stripped.index(c) for c in candidates if c in stripped), None)
        if index is None:
            missing.append(wanted)
        else:
            found.append(index)
    found += [i for pattern in patterns for i, line in enumerate(lines) if re.search(pattern, line)]
    chosen = sorted(list(dict.fromkeys(found))[:MAX_KEY_LINES])
    return [(i + 1, stripped[i]) for i in chosen], missing


LINE_HINT_INTRO = "These lines of app.py are essential for the exploit:"


def line_hint(found: list[tuple[int, str]]) -> str:
    return "\n".join([LINE_HINT_INTRO, *(f"line {number}: {text}" for number, text in found)])


# --- task sheet ----------------------------------------------------------------------------------


def student_texts(meta: Meta, description: str = "", name: str = "") -> dict[str, str]:
    """Every text a student can read, for the spoiler check (V1)."""
    texts = {"name": name, "description": description}
    if meta.task:
        t = meta.task
        texts |= {"scenario": t.scenario, "goal": t.goal, "flag_location": t.flag_location,
                  "buzzwords": " | ".join(t.buzzwords)}
        for n, table in enumerate(t.example_tables):
            cells = [table.title, table.note, *table.columns, *(c for row in table.rows for c in row)]
            texts[f"example_tables[{n}]"] = " | ".join(cells)
    return texts


FLAG_SHAPED = re.compile(r"flagloop\{[A-Za-z0-9_]{8,64}\}")


def spoilers_in(texts: dict[str, str], spoilers: list[str]) -> list[str]:
    """Spoiler terms as whole words ('union' does not match 'reunion'), plus flag-shaped strings."""
    hits = []
    for field, text in texts.items():
        hits += [f"{field}: '{term}'" for term in spoilers
                 if re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text.lower())]
        if FLAG_SHAPED.search(text):
            hits.append(f"{field}: flag-shaped string (write flagloop{{…}})")
    return hits


def describe(meta: Meta, vuln_title: str) -> str:
    """challenge.yml description (portal list, ctfcli): the tier's texts as plain text."""
    if meta.task is None:
        return ""
    parts = []
    if shows(meta.tier, "scenario"):
        parts.append(meta.task.scenario)
    parts.append(f"Goal: {meta.task.goal}")
    if shows(meta.tier, "vuln_class"):
        parts.append(f"Vulnerability class: {vuln_title} ({meta.cwe})")
    return "\n\n".join(parts)


def render_task_html(meta: Meta, name: str, vuln_title: str, code_files: dict[str, str]) -> str:
    """dist/task.html: self-contained task sheet (the portal shows it in a sandboxed frame)."""
    tier = meta.tier or "easy"
    return _ENV.get_template("task.html").render(
        meta=meta, name=name, task=meta.task, tier=tier, tier_label=TIER_LABELS[tier],
        show=lambda section: shows(tier, section), vuln_title=vuln_title, rules=RULES,
        code_files=code_files, placeholder=FLAG_PLACEHOLDER,
    )
