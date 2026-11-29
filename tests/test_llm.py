import pytest
from pydantic import BaseModel

from flagloop import llm

HAIKU = "eu.anthropic.claude-haiku-5-5"
NOVA_PRO = "eu.amazon.nova-pro-v1:0"


class Answer(BaseModel):
    ok: bool


def test_aliases_resolve_and_env_overrides():
    tm = llm.resolve("generator", env={})
    assert (tm.model_id, tm.fallback_id, tm.max_tokens) == (HAIKU, NOVA_PRO, 12000)
    assert llm.resolve("generator", env={"FLAGLOOP_MODEL_GENERATOR": "nova-lite"}).model_id == "eu.amazon.nova-lite-v1:0"
    assert llm.resolve("grader", env={"FLAGLOOP_MODEL_GRADER": "some.full-id"}).model_id == "some.full-id"
    assert llm.resolve("review", env={}).max_tokens == llm.DEFAULT_MAX_TOKENS


def test_every_task_resolves_to_an_allowed_model():
    allowed = set(llm.load_config()["aliases"].values())
    for task in llm.load_config()["tasks"]:
        tm = llm.resolve(task, env={})
        assert tm.model_id in allowed and tm.fallback_id in allowed | {None}


def test_refusal_falls_back(monkeypatch):
    calls = []

    def backend(model_id, system, user, output, max_tokens, temperature):
        calls.append(model_id)
        return llm.REFUSED if model_id == HAIKU else output(ok=True)

    monkeypatch.setattr(llm, "BACKEND", backend)
    assert llm.structured("generator", "sys", "user", Answer, log=False).ok
    assert calls == [HAIKU, NOVA_PRO]


def test_all_refuse_raises(monkeypatch):
    monkeypatch.setattr(llm, "BACKEND", lambda *a: llm.REFUSED)
    with pytest.raises(llm.RefusalError):
        llm.structured("generator", "sys", "user", Answer, log=False)


def test_one_repair_retry_on_invalid_output(monkeypatch):
    attempts = []

    def flaky(model_id, system, user, output, max_tokens, temperature):
        attempts.append(user)
        if len(attempts) == 1:
            raise ValueError("no JSON object in response")
        return output(ok=True)

    monkeypatch.setattr(llm, "BACKEND", flaky)
    assert llm.structured("grader", "sys", "user", Answer, log=False).ok
    assert len(attempts) == 2 and "previous answer was invalid" in attempts[1]


class FakeBedrock:
    def __init__(self, response):
        self.response, self.request = response, None

    def converse(self, **kwargs):
        self.request = kwargs
        return self.response


def converse_with(monkeypatch, response):
    fake = FakeBedrock(response)
    monkeypatch.setattr(llm, "_bedrock", lambda: fake)
    return fake


def reply(text, stop="end_turn"):
    return {"stopReason": stop, "output": {"message": {"content": [{"text": text}]}}}


def test_converse_parses_fenced_json_and_sets_max_tokens(monkeypatch):
    fake = converse_with(monkeypatch, reply('Sure:\n```json\n{"ok": true}\n```'))
    assert llm._converse_call(HAIKU, "sys", "user", Answer, 123).ok
    assert fake.request["inferenceConfig"] == {"maxTokens": 123}
    assert '"ok"' in fake.request["system"][0]["text"]  # schema is in the system prompt


def test_converse_content_filter_is_a_refusal(monkeypatch):
    converse_with(monkeypatch, reply("", stop="content_filtered"))
    assert llm._converse_call(HAIKU, "sys", "user", Answer, 100) is llm.REFUSED


def test_converse_truncation_raises_for_repair(monkeypatch):
    converse_with(monkeypatch, reply('{"ok": tr', stop="max_tokens"))
    with pytest.raises(ValueError, match="max_tokens"):
        llm._converse_call(HAIKU, "sys", "user", Answer, 100)


def test_classification_task_runs_at_temperature_zero(monkeypatch):
    """Live run 2026-11-28: the injection screen flagged the same honest writeup once and passed it once."""
    seen = []

    def backend(model_id, system, user, output, max_tokens, temperature):
        seen.append(temperature)
        return output(ok=True)

    monkeypatch.setattr(llm, "BACKEND", backend)
    llm.structured("injection_screen", "sys", "user", Answer, log=False)
    llm.structured("grader", "sys", "user", Answer, log=False)
    assert seen == [0.0, None]


def test_converse_sends_temperature_only_when_set(monkeypatch):
    fake = converse_with(monkeypatch, reply('{"ok": true}'))
    llm._converse_call(HAIKU, "sys", "user", Answer, 50, 0.0)
    assert fake.request["inferenceConfig"] == {"maxTokens": 50, "temperature": 0.0}
