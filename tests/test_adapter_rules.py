from flagloop.adapter.rules import recommend
from flagloop.schemas import DailyReport
from tests.conftest import doc_example


def report(**overrides) -> DailyReport:
    data = doc_example("7.7")
    data.pop("recommendation")
    data.update(overrides)
    return DailyReport.model_validate(data)


def test_fast_and_broad_solves_raise_difficulty():
    rec = recommend("web", [("sqli", report(solve_rate=0.9, median_minutes_to_solve=10))])
    assert rec.difficulty_delta == 1 and not rec.free_hint


def test_few_solves_lower_difficulty_with_free_hint():
    rec = recommend("web", [("sqli", report(solve_rate=0.2))])
    assert rec.difficulty_delta == -1 and rec.free_hint


def test_weak_mitigation_triggers_fix_mode():
    rec = recommend("web", [("sqli", report())])  # example: mitigation avg 1.6
    assert rec.next_mode == "fix" and "mitigation" in rec.focus


def test_good_mitigation_stays_in_break_mode():
    good = report(rubric_avg={"root_cause": 3, "exploitation": 3, "impact": 3, "mitigation": 3, "clarity": 3})
    assert recommend("web", [("sqli", good)]).next_mode == "break"


def test_vuln_class_stays_without_week_topic():
    good = report(solve_rate=0.7, writeups=10, writeups_with_correct_mitigation=6)
    assert recommend("web", [("idor", good), ("sqli", good)]).vuln_class == "sqli"


def test_week_topic_takes_precedence():
    assert recommend("web", [("sqli", report())], week_topic="jwt").vuln_class == "jwt"


def test_empty_history_lets_generator_pick_the_template():
    rec = recommend("crypto", [])
    assert rec.vuln_class == "" and rec.difficulty_delta == 0 and rec.next_mode == "break"
    assert recommend("web", [], week_topic="jwt").vuln_class == "jwt"


def test_empty_day_keeps_parameters_instead_of_fix_mode():
    empty = report(participants=0, solves=0, solve_rate=0.0, median_minutes_to_solve=None, writeups=0,
                   writeups_with_flag=0, writeups_with_correct_mitigation=0, misconceptions=[],
                   unintended_solutions=[], suspected_injections=0,
                   rubric_avg={"root_cause": 0, "exploitation": 0, "impact": 0, "mitigation": 0, "clarity": 0})
    rec = recommend("web", [("sqli", empty)])
    assert (rec.next_mode, rec.difficulty_delta, rec.free_hint) == ("break", 0, False)
    assert rec.vuln_class == "sqli" and "No activity" in rec.notes


def test_solves_without_writeups_do_not_trigger_fix_mode():
    no_writeups = report(writeups=0, writeups_with_flag=0, writeups_with_correct_mitigation=0, suspected_injections=0,
                         rubric_avg={"root_cause": 0, "exploitation": 0, "impact": 0, "mitigation": 0, "clarity": 0})
    assert recommend("web", [("sqli", no_writeups)]).next_mode == "break"
