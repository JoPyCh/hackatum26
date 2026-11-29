"""Signed launch tokens (PROJECT.md §7.2): the portal signs, flagsvc verifies.

    token = base64url("<user_ref>|<challenge_id>|<exp>") + "." + hex(HMAC-SHA256)[:32]

Cookie- and URL-safe. Uses a different secret than the flag MAC.
"""

import base64
import hashlib
import hmac
import time

from .flags import CHALLENGE_ID_RE, USER_ACTOR_RE

_MAC_LEN = 32


def _sig(secret: bytes, payload: bytes) -> str:
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()[:_MAC_LEN]


def sign(secret: bytes, user_ref: str, challenge_id: str, exp: int) -> str:
    if not USER_ACTOR_RE.match(user_ref):
        raise ValueError(f"invalid user ref: {user_ref!r}")
    if not CHALLENGE_ID_RE.match(challenge_id):
        raise ValueError(f"invalid challenge id: {challenge_id!r}")
    payload = f"{user_ref}|{challenge_id}|{int(exp)}".encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    return f"{encoded}.{_sig(secret, payload)}"


def verify(secret: bytes, token: str, challenge_id: str, now: int | None = None) -> str | None:
    """Return the user ref if the token is valid, unexpired and for this challenge, else None."""
    try:
        encoded, sig = token.split(".", 1)
        payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        user_ref, token_challenge, exp = payload.decode().split("|")
    except (ValueError, UnicodeDecodeError):
        return None
    if not hmac.compare_digest(_sig(secret, payload), sig):
        return None
    if token_challenge != challenge_id or not USER_ACTOR_RE.match(user_ref):
        return None
    if int(exp) < int(time.time() if now is None else now):
        return None
    return user_ref
