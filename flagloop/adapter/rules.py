"""Adaptation rules (PROJECT.md §10): hard parameters for day N+1.

The LLM only phrases the `rationale` afterwards (adapter/handler.py).
"""

from flagloop.schemas import DailyReport, Recommendation


def recommend(category: str, history: list[tuple[str, DailyReport]], week_topic: str | None = None) -> Recommendation:
    """Apply the §10 rules to the most recent report in `history` (oldest first).

    The vuln class stays the same unless a topic of the week is set; an empty class lets the
    generator pick the category's template (day 1). A learning path is a possible idea (§4 Could).
    """
    if not history:
        return Recommendation(difficulty_delta=0, next_mode="break", vuln_class=week_topic or "")

    report = history[-1][1]
    vuln_class = week_topic or history[-1][0]
    if report.participants == 0 and report.solves == 0 and report.writeups == 0:
        # No data is not a signal: an empty day must not read as "few solves" or "weak mitigations".
        return Recommendation(difficulty_delta=0, next_mode="break", vuln_class=vuln_class,
                              notes="No activity on the last challenge: parameters unchanged.")

    delta, free_hint, focus, notes = 0, False, [], []
    median = report.median_minutes_to_solve

    if report.solve_rate > 0.8 and median is not None and median < 15:
        delta = 1
        notes.append("Solved fast by most: difficulty +1.")
    elif report.participants > 0 and report.solve_rate < 0.3:
        delta, free_hint = -1, True
        notes.append("Few solves: difficulty -1, add a free hint.")

    next_mode = "break"
    graded = report.writeups - report.suspected_injections  # rubric_avg covers only these
    if graded > 0 and report.rubric_avg.mitigation < 2:
        next_mode = "fix"
        focus.append("mitigation")
        notes.append("Weak mitigations: fix-it challenge.")

    if report.unintended_solutions:
        notes.append("Close unintended solutions in the template: " + "; ".join(report.unintended_solutions))
    if report.misconceptions:
        focus.append("misconceptions")
        notes.append("Address misconceptions: " + "; ".join(report.misconceptions))

    return Recommendation(
        difficulty_delta=delta,
        next_mode=next_mode,
        vuln_class=vuln_class,
        free_hint=free_hint,
        focus=focus,
        notes=" ".join(notes),
    )
