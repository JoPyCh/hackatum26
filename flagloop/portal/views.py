"""Project the existing portal context onto the browser's presentation data."""

import time

from flagloop.portal.repo import Challenge


def challenge_card(challenge: Challenge) -> dict:
    return {
        "id": challenge.id,
        "name": challenge.name,
        "tier": challenge.tier,
        "status": challenge.status,
        "rationale": challenge.rationale,
    }


def feedback(grade: dict | None) -> dict | None:
    if grade is None:
        return None
    if grade.get("suspected_injection"):
        return {"suspected_injection": True}
    return {"scores": grade["scores"], "feedback": grade["feedback"]}


def dashboard_category(challenge: Challenge, now: float) -> str | None:
    if challenge.status == "retired" or (
        challenge.deadline_at is not None and challenge.deadline_at <= now
    ):
        return "finished"
    if challenge.status == "awaiting_approval" and challenge.approved_for_deploy:
        return "ready_to_deploy"
    return {
        "awaiting_approval": "awaiting_approval",
        "live": "deployed",
        "stopped": "ready_to_deploy",
    }.get(challenge.status)


def portal_view(template: str, context: dict) -> dict:
    page = template.removesuffix(".html")
    user = context["user"]
    view = {"page": page, "user": {"name": user.name, "role": user.role}}
    if page == "index":
        view["challenges"] = [challenge_card(challenge) for challenge in context["challenges"]]
    elif page == "challenge":
        challenge = context["chal"]
        view.update({
            "challenge": {**challenge_card(challenge), "description": challenge.description},
            "hints": challenge.hints[:context["hints_unlocked"]],
            "hint_count": len(challenge.hints),
            "writeups": [
                {"id": writeup.writeup_id, "grade": feedback(writeup.grade)}
                for writeup in context["writeups"]
            ],
        })
        for field in ("message", "launch_url", "has_task", "solved", "demo_feedback",
                      "writeup_template", "draft", "writeup_saved", "gave_up", "outline", "line_hint_waiting"):
            view[field] = context[field]
    elif page == "profile":
        view["profile"] = context["profile"]
        view["history"] = context["history"]
    elif page == "dashboard":
        view.update(message=context["message"], demo_feedback=context["demo_feedback"], rows=[])
        now = time.time()
        for row in context["rows"]:
            report = row["report"]
            recommendation = report.recommendation if report else None
            view["rows"].append({
                **{key: value for key, value in row.items() if key not in {"chal", "report"}},
                "challenge": challenge_card(row["chal"]),
                "category": dashboard_category(row["chal"], now),
                "recommendation": (
                    {"topic": recommendation.vuln_class, "notes": recommendation.notes}
                    if recommendation else None
                ),
            })
    return view
