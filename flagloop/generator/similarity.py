"""Similarity check V9 (PROJECT.md §8). Runs in the generator Lambda, before any Docker work.

Three layers, cheapest first: the fingerprint (identical twists), word 3-gram overlap (with an
LLM judge for borderline scores), and embeddings for the same idea in other words.

Templates share a code skeleton on purpose, so we compare only the variable parts:
the fingerprint (template + twists) and the text of description, intended solution
and the diff of src/ against the template.
"""

import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from pydantic import Field

from flagloop import llm
from flagloop.schemas import Meta
from flagloop.schemas.base import Strict

PROMPT = Path(__file__).with_name("prompts") / "similarity_judge.md"

HIGH = 0.6  # above: too similar (starting value, tune after the first challenges)
LOW = 0.4  # between LOW and HIGH: the judge model decides (task "similarity_judge", judge())
WINDOW_DAYS = 30
# Cosine similarity of embeddings at or above which two challenges count as the same idea.
# Calibrated on 21 drafts (2026-11-28): most reworded repeats of one twist scored 0.78-0.88 (two only
# 0.57-0.64 and slip through), a different twist of the SQLi template about 0.65 at most.
# A template can override it (`max_similarity`).
MAX_COSINE = 0.75


@dataclass(frozen=True)
class SimilarityResult:
    verdict: Literal["ok", "too_similar", "borderline"]
    other_id: str | None = None
    score: float = 0.0
    reason: str = ""


def fingerprint(meta: Meta) -> tuple[str, tuple[str, ...]]:
    return meta.template_id, tuple(sorted(t.strip().lower() for t in meta.twists))


def shingles(text: str, n: int = 3) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) < n:
        return {tuple(words)} if words else set()
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 0.0
    return len(a & b) / len(a | b)


def recent_of(candidate: Meta, previous: list[tuple[Meta, str]]) -> list[tuple[Meta, str]]:
    return [(m, t) for m, t in previous if timedelta(0) <= candidate.date - m.date <= timedelta(days=WINDOW_DAYS)]


def semantic(candidate: Meta, candidate_text: str, previous: list[tuple[Meta, str]],
             limit: float = MAX_COSINE, cache: dict[str, list[float]] | None = None) -> SimilarityResult:
    """Compare embeddings with every earlier challenge in the window.

    Fails open: without the embedding model the earlier layers remain. `cache` keeps the vectors of
    earlier challenges across the attempts of one generation.
    """
    cache = {} if cache is None else cache

    def vector(text: str) -> list[float]:
        if text not in cache:
            cache[text] = llm.embed(text)
        return cache[text]

    recent = recent_of(candidate, previous)
    if not recent:
        return SimilarityResult("ok")
    try:
        mine = vector(candidate_text)
        score, other = max((sum(a * b for a, b in zip(mine, vector(text))), meta.id) for meta, text in recent)
    except Exception as exc:  # noqa: BLE001 - advisory layer; generation must go on
        print(f"V9: embeddings unavailable ({type(exc).__name__}: {str(exc)[:200]})")
        return SimilarityResult("ok", reason=f"embeddings unavailable ({type(exc).__name__})")
    verdict = "too_similar" if score >= limit else "ok"
    return SimilarityResult(verdict, other, round(score, 3), "same idea (embedding)")


def check(candidate: Meta, candidate_text: str, previous: list[tuple[Meta, str]]) -> SimilarityResult:
    """previous: (meta, text) of earlier challenges; text = description + intended solution + src diff."""
    recent = recent_of(candidate, previous)
    for meta, _ in recent:
        if fingerprint(meta) == fingerprint(candidate):
            return SimilarityResult("too_similar", meta.id, 1.0, "same template and twists")

    cand = shingles(candidate_text)
    best = SimilarityResult("ok")
    for meta, text in recent:
        score = jaccard(cand, shingles(text))
        if score > best.score:
            best = SimilarityResult("ok", meta.id, round(score, 3), "text overlap")
    if best.score > HIGH:
        return SimilarityResult("too_similar", best.other_id, best.score, best.reason)
    if best.score >= LOW:
        return SimilarityResult("borderline", best.other_id, best.score, best.reason)
    return best


class JudgeVerdict(Strict):
    repeat: bool
    reason: str = Field("", max_length=500)


def judge(result: SimilarityResult, candidate_text: str, previous: list[tuple[Meta, str]]) -> SimilarityResult:
    """Borderline → the similarity_judge model decides "too_similar" or "ok" (§8).

    Fails open: if the judge is unavailable or refuses, the challenge is accepted, as before the
    judge existed. Any other verdict passes through unchanged.
    """
    if result.verdict != "borderline":
        return result
    other_text = next((text for meta, text in previous if meta.id == result.other_id), None)
    if other_text is None:
        return SimilarityResult("ok", result.other_id, result.score, "borderline; earlier text not found")
    user = f"<earlier>\n{other_text}\n</earlier>\n\n<candidate>\n{candidate_text}\n</candidate>"
    try:
        verdict = llm.structured("similarity_judge", PROMPT.read_text(encoding="utf-8"), user, JudgeVerdict)
    except Exception as exc:  # noqa: BLE001 - the judge is advisory; generation must go on
        return SimilarityResult("ok", result.other_id, result.score, f"borderline; judge unavailable ({type(exc).__name__})")
    return SimilarityResult("too_similar" if verdict.repeat else "ok", result.other_id, result.score,
                            f"judge: {verdict.reason}" if verdict.reason else "judge")
