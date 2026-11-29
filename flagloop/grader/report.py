"""Daily report aggregation (PROJECT.md §7.7, §9). Deterministic; no LLM.

The teacher summary text is a separate LLM step (task "report" in models.toml).
"""

import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from flagloop.schemas import CRITERIA, DailyReport, Grade, RubricAvg


@dataclass
class PortalStats:
    """Numbers the portal knows (DynamoDB)."""

    participants: int
    solves: int
    solve_minutes: list[float] = field(default_factory=list)
    hints_unlocked: int = 0
    foreign_flags: int = 0


@dataclass
class FlagCounts:
    """Numbers flagsvc knows (synced by the worker)."""

    flags_generated: int = 0
    flag_actors: int = 0


def rubric_average(grades: list[Grade]) -> RubricAvg:
    """Suspected injections are excluded: their scores are not applied automatically."""
    usable = [g for g in grades if not g.suspected_injection]
    if not usable:
        return RubricAvg(**{c: 0.0 for c in CRITERIA})
    return RubricAvg(**{c: round(statistics.mean(getattr(g.scores, c) for g in usable), 1) for c in CRITERIA})


def build_report(
    challenge_id: str, day: date, grades: list[Grade], portal: PortalStats, flags: FlagCounts, top_n: int = 5
) -> DailyReport:
    reviewed = [g for g in grades if not g.suspected_injection]
    misconceptions = Counter(m for g in reviewed for m in g.misconceptions)
    unintended = sorted({g.unintended_solution for g in reviewed if g.unintended_solution})
    return DailyReport(
        date=day,
        challenge_id=challenge_id,
        participants=portal.participants,
        flags_generated=flags.flags_generated,
        flag_actors=flags.flag_actors,
        solves=portal.solves,
        solve_rate=round(portal.solves / portal.participants, 2) if portal.participants else 0.0,
        median_minutes_to_solve=statistics.median(portal.solve_minutes) if portal.solve_minutes else None,
        hints_unlocked=portal.hints_unlocked,
        writeups=len(grades),
        writeups_with_flag=sum(g.solved for g in grades),
        writeups_with_correct_mitigation=sum(g.mitigation_correct for g in reviewed),
        foreign_flags=portal.foreign_flags,
        rubric_avg=rubric_average(grades),
        misconceptions=[m for m, _ in misconceptions.most_common(top_n)],
        unintended_solutions=unintended,
        suspected_injections=sum(g.suspected_injection for g in grades),
    )
