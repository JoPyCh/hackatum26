import json
from pathlib import Path

import pytest

from flagloop.flagsvc import counts, flags, tokens

SECRET = b"flag-secret"
LAUNCH = b"launch-secret"
CID = "2026-11-28-sqli-bookstore"


def test_mint_and_verify_roundtrip():
    flag = flags.mint(SECRET, CID, "u7", now=1_800_000_000)
    assert flags.FORMAT_RE.match(flag)
    parsed = flags.verify(SECRET, CID, flag)
    assert parsed and parsed.actor == "u7" and parsed.ts == 1_800_000_000


def test_flag_body_is_uniform_hex():
    flag = flags.mint(SECRET, CID, "uguidea", now=1_800_000_000)
    body = flag[len("flagloop{"):-1]
    assert "_" not in body and all(c in "0123456789abcdef" for c in body)
    assert flags.parse(flag) == flags.ParsedFlag(ts=1_800_000_000, actor="uguidea", mac=body[-16:])


def test_legacy_format_still_verifies():
    ts36, actor = "tp7n5g", "u7"
    legacy = f"flagloop{{{ts36}_{actor}_{flags._mac(SECRET, CID, ts36, actor)}}}"
    assert flags.check_submission(SECRET, CID, legacy, "u7") == "solved"


def test_hex_flag_with_invalid_actor_is_rejected():
    bad = "flagloop{" + "6b49d200" + b"alice".hex() + "0" * 16 + "}"
    assert flags.parse(bad) is None


def test_max_length_actor_fits_format():
    flag = flags.mint(SECRET, CID, "u" + "x" * 11)
    assert flags.FORMAT_RE.match(flag)


@pytest.mark.parametrize("actor", ["", "alice", "u", "u_7", "c" + "x" * 12, "x|y"])
def test_invalid_actors_rejected(actor):
    with pytest.raises(ValueError):
        flags.mint(SECRET, CID, actor)


def test_tampered_mac_is_invalid():
    flag = flags.mint(SECRET, CID, "u7")
    last = flag[-2]
    tampered = flag[:-2] + ("0" if last != "0" else "1") + "}"
    assert flags.verify(SECRET, CID, tampered) is None


def test_wrong_secret_or_challenge_is_invalid():
    flag = flags.mint(SECRET, CID, "u7")
    assert flags.verify(b"other", CID, flag) is None
    assert flags.verify(SECRET, "2026-11-29-other", flag) is None


def test_check_submission_outcomes():
    own = flags.mint(SECRET, CID, "u7")
    other = flags.mint(SECRET, CID, "u8")
    conn = flags.mint(SECRET, CID, "cabc123")
    static = flags.mint(SECRET, CID, flags.STATIC_ACTOR)
    assert flags.check_submission(SECRET, CID, own, "u7") == "solved"
    assert flags.check_submission(SECRET, CID, other, "u7") == "foreign"
    assert flags.check_submission(SECRET, CID, conn, "u7") == "solved"
    assert flags.check_submission(SECRET, CID, static, "u7") == "solved"
    assert flags.check_submission(SECRET, CID, "flagloop{nope_u7_0000000000000000}", "u7") == "invalid"


def test_launch_token_roundtrip_and_rejections():
    token = tokens.sign(LAUNCH, "u7", CID, exp=2_000_000_000)
    assert tokens.verify(LAUNCH, token, CID, now=1_900_000_000) == "u7"
    assert tokens.verify(LAUNCH, token, CID, now=2_000_000_001) is None  # expired
    assert tokens.verify(LAUNCH, token, "2026-11-29-other", now=1_900_000_000) is None
    assert tokens.verify(b"other", token, CID, now=1_900_000_000) is None
    tampered = token[:-1] + ("0" if token[-1] != "0" else "1")
    assert tokens.verify(LAUNCH, tampered, CID, now=1_900_000_000) is None
    assert tokens.verify(LAUNCH, "garbage", CID) is None


def test_flagsvc_server_requires_challenge_key(tmp_path: Path):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from flagloop.flagsvc.server import make_handler

    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(SECRET, LAUNCH, tmp_path / "flags.jsonl"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/flag"

    def post(body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    try:
        token = tokens.sign(LAUNCH, "u7", CID, exp=2_000_000_000)
        status, body = post({"challenge_id": CID, "key": flags.challenge_key(SECRET, CID), "launch_token": token})
        assert status == 200 and body["actor"] == "u7" and flags.verify(SECRET, CID, body["flag"])
        # Code execution in another challenge only knows that challenge's key.
        other_key = flags.challenge_key(SECRET, "2026-11-29-other")
        assert post({"challenge_id": CID, "key": other_key, "conn_id": "cabc"})[0] == 403
        assert post({"challenge_id": CID, "conn_id": "cabc"})[0] == 403
        assert post({"challenge_id": CID, "key": flags.challenge_key(SECRET, CID)})[0] == 400  # no actor
        assert counts.summarize(tmp_path / "flags.jsonl")[CID] == {"flags_generated": 1, "flag_actors": 1}
    finally:
        server.shutdown()


def test_counts_summarize(tmp_path: Path):
    log = tmp_path / "flags.jsonl"
    for actor in ["u1", "u1", "u2", "cabc"]:
        counts.record(log, CID, actor, 1)
    counts.record(log, "2026-11-29-x", "u1", 2)
    summary = counts.summarize(log)
    assert summary[CID] == {"flags_generated": 4, "flag_actors": 3}
    assert summary["2026-11-29-x"] == {"flags_generated": 1, "flag_actors": 1}
    assert all(json.loads(line) for line in log.read_text().splitlines())
