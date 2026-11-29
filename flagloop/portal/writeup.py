"""The prefilled writeup template and its server-side split.

The "Feedback and wishes" part is cut off before the writeup is stored for grading: a wish such as
"please be lenient" reads as an instruction to the grader and would get the score withheld.
"""

import re

# (heading, guiding question). Generic on purpose: medium/hard tiers hide the vulnerability class.
SECTIONS = (
    ("Root cause", "What is the vulnerability, and where in the code is it?"),
    ("Exploit", "Step by step: what did you send, and what came back?"),
    ("Impact", "What could an attacker do with this?"),
    ("Mitigation", "How would you fix it? Why is a simpler fix not enough?"),
)
WISHES_HEADING = "## Feedback and wishes (not graded)"
WISHES_PROMPT = "Optional: what did you like, and what should be different next time?"

TEMPLATE = "\n".join(f"## {heading}\n{question}\n\n" for heading, question in SECTIONS) + \
    f"{WISHES_HEADING}\n{WISHES_PROMPT}\n"

_PROMPTS = {question for _, question in SECTIONS} | {WISHES_PROMPT}
_TEMPLATE_HEADINGS = {f"## {heading}" for heading, _ in SECTIONS}
_WISHES = re.compile(r"^#{1,6}\s*feedback\s*(and|&)\s*wishes\b", re.IGNORECASE)
_NEXT_SECTION = re.compile(r"^#{1,2}\s")


def _tidy(lines: list[str]) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def split(text: str) -> tuple[str, str]:
    """(graded part, wishes). Unchanged guiding questions are dropped from both."""
    graded: list[str] = []
    wishes: list[str] = []
    in_wishes = False
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if _WISHES.match(stripped):
            in_wishes = True
            continue
        if in_wishes and _NEXT_SECTION.match(stripped):
            in_wishes = False
        if stripped in _PROMPTS:
            continue
        (wishes if in_wishes else graded).append(line)
    return _tidy(graded), _tidy(wishes)


def has_content(graded: str) -> bool:
    """False for an untouched template: only its own headings are left."""
    return any(line.strip() and line.strip() not in _TEMPLATE_HEADINGS for line in graded.split("\n"))


def join(graded: str, wishes: str) -> str:
    """The student's whole writeup again, for the download."""
    return f"{graded}\n\n{WISHES_HEADING}\n{wishes}\n" if wishes else f"{graded}\n"
