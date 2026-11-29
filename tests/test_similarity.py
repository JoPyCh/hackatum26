from datetime import date, timedelta

import pytest

from flagloop import llm
from flagloop.generator.similarity import JudgeVerdict, SimilarityResult, check, judge, semantic
from flagloop.schemas import Meta
from tests.conftest import doc_example


def meta(id_: str, day: date, template="web-sqli-flask", twists=("Filter only removes lowercase 'union'",)) -> Meta:
    data = doc_example("7.5")
    data.update(id=id_, date=day.isoformat(), template_id=template, twists=list(twists))
    return Meta.model_validate(data)


TODAY = date(2026, 11, 28)
BOOKSTORE = "A bookstore search lets you find titles. The admin keeps private notes. UNION SELECT via search."
GARAGE = "A car repair shop shows invoices by number. Change the invoice id to read other customers' bills."


def test_same_fingerprint_is_too_similar():
    old = meta("2026-11-20-sqli-a", TODAY - timedelta(days=8))
    new = meta("2026-11-28-sqli-b", TODAY)
    assert check(new, GARAGE, [(old, BOOKSTORE)]).verdict == "too_similar"


def test_same_class_different_twist_and_text_is_ok():
    old = meta("2026-11-20-sqli-a", TODAY - timedelta(days=8))
    new = meta("2026-11-28-sqli-b", TODAY, twists=("Search uses double quotes",))
    assert check(new, GARAGE, [(old, BOOKSTORE)]).verdict == "ok"


def test_high_text_overlap_is_too_similar():
    old = meta("2026-11-20-sqli-a", TODAY - timedelta(days=8))
    new = meta("2026-11-28-sqli-b", TODAY, twists=("other",))
    result = check(new, BOOKSTORE + " Good luck.", [(old, BOOKSTORE)])
    assert result.verdict == "too_similar" and result.other_id == "2026-11-20-sqli-a"


def test_old_challenges_outside_window_are_ignored():
    old = meta("2026-09-01-sqli-a", TODAY - timedelta(days=60))
    new = meta("2026-11-28-sqli-b", TODAY)
    assert check(new, BOOKSTORE, [(old, BOOKSTORE)]).verdict == "ok"


def judged(monkeypatch, answer):
    calls = []

    def fake(task, system, user, output, log=True):
        calls.append((task, user))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(llm, "structured", fake)
    old = meta("2026-11-20-sqli-a", TODAY - timedelta(days=8))
    result = judge(SimilarityResult("borderline", old.id, 0.5, "text overlap"), GARAGE, [(old, BOOKSTORE)])
    return result, calls


def test_borderline_repeat_is_too_similar(monkeypatch):
    result, calls = judged(monkeypatch, JudgeVerdict(repeat=True, reason="Same shop, same notes table."))
    assert result.verdict == "too_similar" and "Same shop" in result.reason
    task, user = calls[0]
    assert task == "similarity_judge"
    assert f"<earlier>\n{BOOKSTORE}\n</earlier>" in user and f"<candidate>\n{GARAGE}\n</candidate>" in user


def test_borderline_new_story_is_ok(monkeypatch):
    result, _ = judged(monkeypatch, JudgeVerdict(repeat=False, reason="Different story and twist."))
    assert result.verdict == "ok"


def test_judge_unavailable_fails_open(monkeypatch):
    result, _ = judged(monkeypatch, llm.RefusalError("all models refused"))
    assert result.verdict == "ok" and "unavailable" in result.reason


def test_non_borderline_skips_the_judge(monkeypatch):
    monkeypatch.setattr(llm, "structured", lambda *a, **k: pytest.fail("judge called"))
    for verdict in ("ok", "too_similar"):
        assert judge(SimilarityResult(verdict), GARAGE, []).verdict == verdict


def fake_embeddings(monkeypatch, vectors):
    calls = []

    def backend(model_id, text):
        calls.append(text)
        return vectors[text]

    monkeypatch.setattr(llm, "EMBED_BACKEND", backend)
    monkeypatch.setattr(llm, "_log", lambda *a: None)
    return calls


def test_same_idea_in_other_words_is_found_by_embeddings(monkeypatch):
    old = meta("2026-11-20-sqli-a", TODAY - timedelta(days=8))
    new = meta("2026-11-28-sqli-b", TODAY, twists=("other",))
    calls = fake_embeddings(monkeypatch, {BOOKSTORE: [1.0, 0.0], GARAGE: [0.8, 0.6], "far": [0.0, 1.0]})
    cache = {}
    assert check(new, GARAGE, [(old, BOOKSTORE)]).verdict == "ok"  # word overlap misses it
    result = semantic(new, GARAGE, [(old, BOOKSTORE)], cache=cache)
    assert (result.verdict, result.other_id, result.score) == ("too_similar", old.id, 0.8)
    assert semantic(new, "far", [(old, BOOKSTORE)], cache=cache).verdict == "ok"
    assert semantic(new, GARAGE, [(old, BOOKSTORE)], limit=0.9, cache=cache).verdict == "ok"
    assert calls == [GARAGE, BOOKSTORE, "far"]  # cached


def test_embeddings_unavailable_fails_open():
    old = meta("2026-11-20-sqli-a", TODAY - timedelta(days=8))
    result = semantic(meta("2026-11-28-sqli-b", TODAY), GARAGE, [(old, BOOKSTORE)])
    assert result.verdict == "ok" and "unavailable" in result.reason
