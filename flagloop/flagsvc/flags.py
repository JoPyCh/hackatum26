"""Flag format, minting and verification (PROJECT.md §7.2).

    flagloop{<ts:8 hex><actor as hex><mac:16 hex>}     one uniform lowercase hex string, no separators
    ts = Unix time (32 bit, big endian), actor = ASCII bytes of the actor id, hex-encoded
    mac = first 16 hex chars of HMAC-SHA256(secret, "<challenge_id>|<ts base36>|<actor>")

The legacy format flagloop{<ts base36>_<actor>_<mac>} still verifies (flags handed out before the switch).

Actors: user refs start with "u", connection ids with "c", static challenges use "static".
None of the parts can contain "|", so the MAC input is unambiguous.
"""

import hashlib
import hmac
import re
import time
from dataclasses import dataclass
from typing import Literal

FORMAT_RE = re.compile(r"^flagloop\{[A-Za-z0-9_]{8,64}\}$")
_FLAG_RE = re.compile(r"^flagloop\{([0-9a-f]{8})((?:[0-9a-f]{2}){1,12})([0-9a-f]{16})\}$")
_LEGACY_FLAG_RE = re.compile(r"^flagloop\{([0-9a-z]{1,8})_([A-Za-z0-9]{1,12})_([0-9a-f]{16})\}$")
CHALLENGE_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
USER_ACTOR_RE = re.compile(r"^u[A-Za-z0-9]{1,11}$")
CONN_ACTOR_RE = re.compile(r"^c[A-Za-z0-9]{1,11}$")
STATIC_ACTOR = "static"
MAC_HEX_LEN = 16

SubmissionResult = Literal["solved", "foreign", "invalid"]


@dataclass(frozen=True)
class ParsedFlag:
    ts: int
    actor: str
    mac: str


def is_valid_actor(actor: str) -> bool:
    return actor == STATIC_ACTOR or bool(USER_ACTOR_RE.match(actor) or CONN_ACTOR_RE.match(actor))


def _base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = digits[r] + out
        if n == 0:
            return out


def _mac(secret: bytes, challenge_id: str, ts36: str, actor: str) -> str:
    msg = f"{challenge_id}|{ts36}|{actor}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:MAC_HEX_LEN]


def mint(secret: bytes, challenge_id: str, actor: str, now: int | None = None) -> str:
    if not CHALLENGE_ID_RE.match(challenge_id):
        raise ValueError(f"invalid challenge id: {challenge_id!r}")
    if not is_valid_actor(actor):
        raise ValueError(f"invalid actor: {actor!r}")
    ts = int(time.time() if now is None else now)
    flag = f"flagloop{{{ts:08x}{actor.encode().hex()}{_mac(secret, challenge_id, _base36(ts), actor)}}}"
    assert FORMAT_RE.match(flag), flag
    return flag


def parse(flag: str) -> ParsedFlag | None:
    flag = flag.strip()
    if m := _FLAG_RE.match(flag):
        actor = bytes.fromhex(m.group(2)).decode("ascii", errors="replace")
        if not is_valid_actor(actor):
            return None
        return ParsedFlag(ts=int(m.group(1), 16), actor=actor, mac=m.group(3))
    if m := _LEGACY_FLAG_RE.match(flag):
        return ParsedFlag(ts=int(m.group(1), 36), actor=m.group(2), mac=m.group(3))
    return None


def verify(secret: bytes, challenge_id: str, flag: str) -> ParsedFlag | None:
    """Return the parsed flag if its MAC is valid for this challenge, else None."""
    parsed = parse(flag)
    if parsed is None or not CHALLENGE_ID_RE.match(challenge_id):
        return None
    expected = _mac(secret, challenge_id, _base36(parsed.ts), parsed.actor)
    if not hmac.compare_digest(expected, parsed.mac):
        return None
    return parsed


def challenge_key(secret: bytes, challenge_id: str) -> str:
    """Per-challenge key for flagsvc requests (env FLAGSVC_KEY in the challenge container).
    Code execution inside challenge X then only yields flags for X."""
    return hmac.new(secret, f"flagsvc|{challenge_id}".encode(), hashlib.sha256).hexdigest()[:32]


def check_submission(secret: bytes, challenge_id: str, flag: str, user_ref: str) -> SubmissionResult:
    """Portal flag check (§7.2): own, connection-id and static flags solve; other users' flags are foreign."""
    parsed = verify(secret, challenge_id, flag)
    if parsed is None:
        return "invalid"
    if parsed.actor in (user_ref, STATIC_ACTOR) or CONN_ACTOR_RE.match(parsed.actor):
        return "solved"
    return "foreign"
