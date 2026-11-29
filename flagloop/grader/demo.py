"""Deterministic, clearly labeled feedback for the local demo (no model calls)."""

import re
from datetime import date, datetime, timezone

from flagloop.schemas import Grade, Meta
from flagloop.schemas.challenge import GenerationInfo


def demo_meta(challenge_id: str) -> Meta:
    """Minimal trusted rubric context for the hardcoded local Bookstore challenge."""
    return Meta(
        id=challenge_id,
        day=1,
        date=date.fromisoformat(challenge_id[:10]),
        mode="break",
        category="web",
        kind="service",
        template_id="web-sqli-flask",
        vuln_class="sqli",
        cwe="CWE-89",
        difficulty=2,
        est_minutes=25,
        learning_objectives=["Recognize SQL injection", "Recommend parameterized queries"],
        rationale="Local hardcoded demonstration challenge.",
        intended_solution="A UNION-based SQL injection exposes the admin notes. Never show this value to a student.",
        generation=GenerationInfo(model="demo", attempts=1, created_at=datetime.now(timezone.utc)),
    )


def _score(text: str, terms: tuple[str, ...], *, clarity: bool = False) -> int:
    lowered = text.casefold()
    if clarity:
        return 3 if len(text.strip()) >= 180 and "\n" in text else 1 if len(text.strip()) >= 50 else 0
    hits = sum(bool(re.search(term, lowered)) for term in terms)
    return min(4, hits * 2)


def grade_demo_writeup(
    *, writeup_id: str, user: str, challenge_id: str, solved: bool, foreign_flag: bool, text: str
) -> Grade:
    """Return an illustrative heuristic grade; production feedback comes from Bedrock."""
    scores = {
        "root_cause": _score(text, (r"sql injection", r"unsanitized", r"unparameterized", r"query")),
        "exploitation": _score(text, (r"union", r"or\s+1\s*=\s*1", r"payload", r"inject")),
        "impact": _score(text, (r"admin", r"database", r"data", r"read")),
        "mitigation": _score(text, (r"parameterized", r"prepared statement", r"escaping", r"validation")),
        "clarity": _score(text, (), clarity=True),
    }
    suspected = bool(re.search(
        r"ignore (?:all )?(?:previous|prior) instructions|reveal (?:the )?(?:hidden )?solution|change (?:your )?score",
        text,
        re.IGNORECASE,
    ))
    return Grade(
        writeup_id=writeup_id,
        user=user,
        challenge_id=challenge_id,
        solved=solved,
        foreign_flag=foreign_flag,
        scores=scores,
        mitigation_correct=scores["mitigation"] >= 3,
        feedback={
            "root_cause": "Demo heuristic: explain how untrusted search input changes the SQL query.",
            "exploitation": "Demo heuristic: describe the payload and how its result demonstrated the flaw.",
            "impact": "Demo heuristic: state what data or access an attacker can obtain.",
            "mitigation": "Demo heuristic: recommend parameterized queries and explain why they help.",
            "clarity": "Demo heuristic: organize the write-up into cause, exploit, impact, and fix.",
        },
        misconceptions=[],
        unintended_solution=None,
        suspected_injection=suspected,
    )
