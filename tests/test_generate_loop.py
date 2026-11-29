"""generate() retry loop: V1 + V9 in-Lambda checks, regeneration, and template fallback (§8).

No Docker, no network: the LLM is faked and V2-V8 are not exercised here.
"""

import json
import re
from datetime import date

import pytest

from flagloop import llm
from flagloop.generator import generate as gen
from flagloop.generator.generate import ChallengeDraft, DraftFile, generate
from flagloop.schemas import Recommendation
from flagloop.storage import LocalStore

TDIR = gen.TEMPLATES / "crypto-cbc-padding-oracle"
APP = (TDIR / "app.py").read_text()
SOLVE = (TDIR / "solve.py").read_text()
REC = Recommendation(difficulty_delta=0, next_mode="break", vuln_class="cbc-padding-oracle")
TODAY = date(2026, 11, 29)


def draft(slug="vault-x", twists=("twist a",), with_app=True) -> ChallengeDraft:
    return ChallengeDraft(
        slug=slug, name="Vault", scenario="A toy vault service.", goal="Open the vault.",
        learning_objectives=["Forge a CBC token with a padding oracle"],
        intended_solution="Use the padding oracle to forge role=admin.", twists=list(twists), est_minutes=40,
        files=[DraftFile(path="app.py", content=APP)] if with_app else [], solve_py=SOLVE,
    )


def fake_llm(drafts, monkeypatch):
    """Serve the given drafts in order from llm.structured; raise if exhausted."""
    seq = iter(drafts)
    monkeypatch.setattr(llm, "structured", lambda *a, **k: next(seq))


def run(store):
    return generate(store, "crypto", REC, rationale="Because.", day=1, today=TODAY, challenge_domain="localhost")


def test_happy_path_writes_dir_and_handout(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug="happy-vault")], monkeypatch)
    cid = run(store)
    assert re.fullmatch(r"2026-11-29-happy-vault-[0-9a-f]{4}", cid)
    assert store.exists(f"challenges/{cid}/meta.json")
    assert store.exists(f"challenges/{cid}/dist/app.py")  # source handout written for services


def test_v1_failure_then_success(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    # First draft omits app.py → V1 "missing files"; second is complete.
    fake_llm([draft(slug="broken", with_app=False), draft(slug="fixed")], monkeypatch)
    assert run(store).startswith("2026-11-29-fixed-")


def test_falls_back_to_template_after_max_attempts(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug=f"broken-{i}", with_app=False) for i in range(3)], monkeypatch)
    cid = run(store)
    import json
    meta = json.loads(store.read_text(f"challenges/{cid}/meta.json"))
    assert cid.startswith("2026-11-29-session-vault-")  # crypto template's fallback slug
    assert meta["generation"]["model"] == "template-fallback"


def test_fallback_keeps_the_target_difficulty(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug=f"broken-{i}", with_app=False) for i in range(3)], monkeypatch)
    cid = generate(store, "crypto", REC, rationale="Because.", day=2, today=TODAY, previous_difficulty=3)
    meta = json.loads(store.read_text(f"challenges/{cid}/meta.json"))
    assert (meta["difficulty"], meta["tier"]) == (3, "easy")  # not the fallback block's 4


def test_topic_switch_is_explained_without_naming_the_class(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug="harder-vault")], monkeypatch)
    rec = Recommendation(difficulty_delta=1, next_mode="break", vuln_class="sqli")
    cid = generate(store, "web", rec, rationale="Solved fast.", day=2, today=TODAY, previous_difficulty=2)
    meta = json.loads(store.read_text(f"challenges/{cid}/meta.json"))
    assert (meta["template_id"], meta["category"], meta["difficulty"]) == ("crypto-cbc-padding-oracle", "crypto", 3)
    assert meta["rationale"] == f"Solved fast. {gen.TOPIC_SWITCH_NOTE[1]}"
    assert "padding" not in meta["rationale"].lower() and "[" not in meta["rationale"]


def test_v9_too_similar_then_success(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    # A prior challenge with the same template and twists already exists.
    gen.materialize_from_template(store, "crypto-cbc-padding-oracle", today=date(2026, 11, 28))
    prior_twists = ["The uid sits in the first block, so naive IV bit-flipping of the role corrupts it and is rejected"]
    fake_llm([draft(slug="dup", twists=prior_twists), draft(slug="novel", twists=["a brand new twist"])], monkeypatch)
    assert run(store).startswith("2026-11-29-novel-")


def test_fix_mode_is_clamped_to_break_until_templates_support_it(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug="fix-vault")], monkeypatch)
    fix = REC.model_copy(update={"next_mode": "fix"})
    cid = generate(store, "crypto", fix, rationale="Because.", day=2, today=TODAY, challenge_domain="localhost")
    meta = gen.Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
    assert meta.mode == "break"
    assert "fix mode not supported" in meta.rationale


def test_empty_vuln_class_uses_category_template_without_substitution_note(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug="day-one")], monkeypatch)
    any_class = REC.model_copy(update={"vuln_class": ""})
    cid = generate(store, "crypto", any_class, rationale="Day 1.", day=1, today=TODAY, challenge_domain="localhost")
    meta = gen.Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
    assert meta.vuln_class == "cbc-padding-oracle" and "no template" not in meta.rationale


def test_parallel_generations_with_the_same_slug_get_different_ids():
    """Live run 2026-11-28: two generator Lambdas drafted the same slug and overwrote one challenge dir."""
    ids = {gen.new_challenge_id(TODAY, "web-sqli-lantern-catalog") for _ in range(50)}
    assert len(ids) > 40 and all(len(i) <= 56 and re.fullmatch(r"2026-11-29-web-sqli-lantern-catalog-[0-9a-f]{4}", i) for i in ids)


def test_retry_after_a_spoiler_is_not_rejected_as_too_similar_to_its_own_failed_draft(tmp_path, monkeypatch):
    """Since ids carry a random suffix, every attempt is a new dir. A retry that only fixes a spoiler keeps
    its twists; V9 must not compare it against the failed attempt (or a failed pass-back predecessor)."""
    store = LocalStore(tmp_path)
    spoiled = draft(slug="vault-a", twists=("twist a",)).model_copy(update={"buzzwords": ["forge the cookie"]})
    fixed = draft(slug="vault-a", twists=("twist a",))
    fake_llm([spoiled, fixed], monkeypatch)
    cid = run(store)
    meta = gen.Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
    assert meta.generation.attempts == 2 and meta.generation.model != "template-fallback"


def test_failed_validations_are_not_v9_references(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    fake_llm([draft(slug="vault-old", twists=("twist a",))], monkeypatch)
    old = run(store)
    store.write_text(f"challenges/{old}/validation.json", json.dumps({"passed": False}))
    fake_llm([draft(slug="vault-new", twists=("twist a",))], monkeypatch)
    meta = gen.Meta.model_validate_json(store.read_text(f"challenges/{run(store)}/meta.json"))
    assert meta.generation.attempts == 1  # same twists as a draft that failed Docker validation: allowed


def test_rejected_attempts_are_marked_failed_and_never_v9_references(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    spoiled = draft(slug="vault-b", twists=("twist b",)).model_copy(update={"buzzwords": ["forge the cookie"]})
    fake_llm([spoiled, draft(slug="vault-b", twists=("twist c",))], monkeypatch)
    run(store)
    rejected = [k.split("/")[1] for k in store.list("challenges/") if k.endswith("/validation.json")]
    assert len(rejected) == 1 and gen.failed_validation(store, rejected[0])
    references = [meta.id for meta, _ in gen.load_previous(store, exclude=set())]
    assert rejected[0] not in references and len(references) == 1  # only the accepted draft counts for V9


def test_invented_key_lines_are_sent_back_and_real_ones_become_the_last_hint(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    invented = draft(slug="vault-k").model_copy(update={"key_lines": ["return magic()"]})
    real = draft(slug="vault-k2").model_copy(update={"key_lines": ["return unpad(plain, BLOCK)"]})
    fake_llm([invented, real], monkeypatch)
    cid = run(store)
    meta = gen.Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
    assert meta.generation.attempts == 2
    assert "return unpad(plain, BLOCK)" in store.read_text(f"challenges/{cid}/challenge.yml")


def test_embedding_repeats_are_retried_but_never_force_the_fallback(tmp_path, monkeypatch):
    store = LocalStore(tmp_path)
    gen.materialize_from_template(store, "crypto-cbc-padding-oracle", today=date(2026, 11, 28))
    monkeypatch.setattr(llm, "EMBED_BACKEND", lambda model_id, text: [1.0])  # everything looks identical
    monkeypatch.setattr(llm, "_log", lambda *a: None)
    fake_llm([draft(slug=f"again-{i}", twists=(f"twist {i}",)) for i in range(3)], monkeypatch)
    cid = run(store)
    meta = gen.Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
    assert cid.startswith("2026-11-29-again-2-") and meta.generation.attempts == 3


def test_earlier_twists_go_into_the_prompt_only_where_the_twist_may_vary(tmp_path):
    store = LocalStore(tmp_path)
    gen.materialize_from_template(store, "web-sqli-flask", today=date(2026, 11, 28))
    gen.materialize_from_template(store, "crypto-cbc-padding-oracle", today=date(2026, 11, 28))
    previous = gen.load_previous(store, exclude=set())
    sqli = gen.load_template("web-sqli-flask")
    used = gen.used_twists(sqli, previous)
    assert used == ["The security filter only removes the lowercase word 'union'"]
    assert used[0] in gen.build_prompt(sqli, REC, 2, None, used)
    assert gen.used_twists(gen.load_template("crypto-cbc-padding-oracle"), previous) == []
