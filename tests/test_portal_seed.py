import yaml

from flagloop.portal import seed
from flagloop.portal.repo import DynamoRepo
from flagloop.schemas import ChallengeYml, Meta
from tests.conftest import doc_example


class FakeStore:
    def __init__(self):
        self.meta = Meta.model_validate(doc_example("7.5"))
        self.challenge = ChallengeYml.model_validate(doc_example("7.4")).model_copy(update={"state": "visible"})

    def read_text(self, key):
        if key.endswith("meta.json"):
            return self.meta.model_dump_json()
        challenge = self.challenge.model_dump(mode="json")
        challenge["state"] = "visible"
        if self.challenge.state == "hidden":
            challenge["state"] = "hidden"
        return yaml.safe_dump(challenge)


class FakeRepo:
    def __init__(self):
        self.users = []
        self.challenge = None

    def upsert_user(self, token, user):
        self.users.append((token, user))

    def upsert_challenge(self, challenge):
        self.challenge = challenge


def test_seed_creates_live_summary_and_random_login_tokens(monkeypatch):
    store, repo = FakeStore(), FakeRepo()
    monkeypatch.setattr(seed, "default_store", lambda: store)
    monkeypatch.setattr(DynamoRepo, "from_env", lambda: repo)

    links = seed.seed_live_challenge(store.meta.id)

    assert repo.challenge.id == store.meta.id
    assert repo.challenge.status == "live"
    assert repo.challenge.hints == [hint.content for hint in store.challenge.hints]
    assert repo.challenge.rationale == store.meta.rationale
    assert [user.role for _, user in repo.users] == ["student", "student", "teacher"]
    assert len({token for token, _ in repo.users}) == 3
    assert all(len(token) >= 40 for token, _ in repo.users)
    assert len(links) == 3
    from flagloop.flagsvc import tokens
    for _, user in repo.users:  # refs must be signable into launch tokens (live run 2026-11-28: 500 otherwise)
        assert tokens.sign(b"secret", user.user_ref, store.meta.id, exp=2_000_000_000)


def test_seed_rejects_hidden_challenges(monkeypatch):
    store = FakeStore()
    repo = FakeRepo()
    monkeypatch.setattr(seed, "default_store", lambda: store)
    monkeypatch.setattr(DynamoRepo, "from_env", lambda: repo)
    store.challenge = store.challenge.model_copy(update={"state": "hidden"})

    import pytest

    with pytest.raises(ValueError, match="visible challenge"):
        seed.seed_live_challenge(store.meta.id)
