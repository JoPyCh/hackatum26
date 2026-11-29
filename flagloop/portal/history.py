"""A student's past submissions for the learning profile (only their own records)."""

import time
from datetime import datetime, timezone

from flagloop.portal.repo import Challenge, Repo, Writeup
from flagloop.portal.views import dashboard_category, feedback


def format_time(seconds: int | None) -> str:
    if seconds is None:
        return "date unknown"
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def finished(challenge: Challenge, now: float | None = None) -> bool:
    """Ended or retired for good. Only then may students see the reference solve.py.

    A live challenge with a passed deadline still accepts flags, so it does not count yet.
    """
    if challenge.status in ("live", "deploying"):
        return False
    return dashboard_category(challenge, time.time() if now is None else now) == "finished"


def _challenge_day(challenge_id: str) -> int:
    """Fallback sort date for records without a timestamp."""
    try:
        return int(datetime.fromisoformat(challenge_id[:10]).replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return 0


def entry(repo: Repo, user_ref: str, challenge: Challenge) -> dict | None:
    """Everything this user handed in for one challenge; None if nothing."""
    writeups: list[Writeup] = repo.writeups(challenge.id, user_ref)
    log = repo.submission_log(user_ref, challenge.id)
    gave_up = repo.has_given_up(user_ref, challenge.id)
    if not (writeups or log or gave_up):
        return None
    times = [t for t, _ in log] + [w.created_at for w in writeups if w.created_at]
    latest = max(times, default=None)
    solved_at = next((t for t, result in log if result == "solved"), None)
    writeups = sorted(writeups, key=lambda w: w.created_at or 0, reverse=True)
    return {
        "challenge": {"id": challenge.id, "name": challenge.name, "tier": challenge.tier},
        "sort_time": latest or _challenge_day(challenge.id),
        "date": format_time(latest),
        "finished": finished(challenge),
        "gave_up": gave_up,
        "stats": {
            "solved": solved_at is not None,
            "solved_at": format_time(solved_at) if solved_at else None,
            "flag_attempts": len(log),
            "hints_unlocked": repo.hints_unlocked(user_ref, challenge.id),
            "writeups": len(writeups),
        },
        "writeups": [{"id": w.writeup_id, "date": format_time(w.created_at), "has_solve": w.has_solve,
                      "grade": feedback(w.grade)} for w in writeups],
    }


def history(repo: Repo, user_ref: str) -> list[dict]:
    """Newest first. Reads every challenge summary: fine at prototype size."""
    entries = [e for e in (entry(repo, user_ref, c) for c in repo.challenges()) if e]
    return sorted(entries, key=lambda e: e["sort_time"], reverse=True)
