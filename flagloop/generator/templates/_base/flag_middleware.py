"""Fixed flag middleware (PROJECT.md §7.2). DO NOT MODIFY in generated challenges.

The generator copies this file into every service challenge; validator V1 checks
its hash. It runs inside the (untrusted) challenge container, so it is stdlib-only
and holds no secret: flags come from flagsvc over the internal network.

What it does, per request:
1. Remembers the actor: a launch token from `?flagloop_launch=` (kept as a cookie),
   otherwise a random connection id cookie (`c…`).
2. Buffers the app's response. If the response contains FLAG_MARKER and the request
   did not, it asks flagsvc for one fresh flag and replaces every marker with it.
3. Recomputes Content-Length, adds its cookies, never leaks the marker.

Env (set by validator/deployer): FLAG_MARKER, CHALLENGE_ID, FLAGSVC_URL, FLAGSVC_KEY.

Usage in a Flask template:
    from flag_middleware import FlagMiddleware
    app.wsgi_app = FlagMiddleware(app.wsgi_app)
"""

import io
import json
import os
import re
import secrets
import string
import urllib.request
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, unquote_to_bytes

LAUNCH_PARAM = "flagloop_launch"
LAUNCH_COOKIE = "flagloop_launch"
CONN_COOKIE = "flagloop_conn"
MAX_BODY = 1_000_000
UNAVAILABLE = b"[flag service unavailable, try again]"
_FLAG_RE = re.compile(rb"^flagloop\{[A-Za-z0-9_]{8,64}\}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_=.-]{1,256}$")
_CONN_RE = re.compile(r"^c[a-z0-9]{1,11}$")
_ALPHABET = string.ascii_lowercase + string.digits


def _cookie(cookies: SimpleCookie, name: str) -> str | None:
    morsel = cookies.get(name)
    return morsel.value if morsel else None


class FlagMiddleware:
    def __init__(self, app, marker=None, challenge_id=None, flagsvc_url=None, fetch=None, key=None):
        self.app = app
        self.marker = (marker or os.environ["FLAG_MARKER"]).lower().encode()
        self.challenge_id = challenge_id or os.environ["CHALLENGE_ID"]
        self.key = key or os.environ.get("FLAGSVC_KEY", "")
        self.flagsvc_url = flagsvc_url or os.environ.get("FLAGSVC_URL", "http://flagsvc:8080")
        self.fetch = fetch or self._fetch_flag

    def __call__(self, environ, start_response):
        body = self._read_body(environ)
        try:
            cookies = SimpleCookie(environ.get("HTTP_COOKIE", ""))
        except CookieError:
            cookies = SimpleCookie()
        query = parse_qs(environ.get("QUERY_STRING", ""))
        set_cookies = []

        launch = (query.get(LAUNCH_PARAM) or [None])[0]
        if launch and _TOKEN_RE.match(launch):
            set_cookies.append(f"{LAUNCH_COOKIE}={launch}; Path=/; HttpOnly; SameSite=Lax")
        else:
            launch = _cookie(cookies, LAUNCH_COOKIE)
            if launch and not _TOKEN_RE.match(launch):
                launch = None

        conn = _cookie(cookies, CONN_COOKIE)
        if not conn or not _CONN_RE.match(conn):
            conn = "c" + "".join(secrets.choice(_ALPHABET) for _ in range(10))
            set_cookies.append(f"{CONN_COOKIE}={conn}; Path=/; HttpOnly; SameSite=Lax")

        reflected = self._request_contains_marker(environ, body)

        captured = {}
        chunks = []

        def capture(status, headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = list(headers)
            return chunks.append  # legacy write() callable

        result = self.app(environ, capture)
        try:
            for chunk in result:
                chunks.append(chunk)
        finally:
            if hasattr(result, "close"):
                result.close()

        data = b"".join(chunks)
        if not reflected and self.marker in data.lower():
            flag = self.fetch(
                {"challenge_id": self.challenge_id, "key": self.key, "launch_token": launch, "conn_id": conn}
            )
            if flag and _FLAG_RE.match(flag.encode()):
                replacement = flag.encode()
            else:
                replacement = UNAVAILABLE
            data = re.sub(re.escape(self.marker), lambda _m: replacement, data, flags=re.IGNORECASE)

        headers = [(k, v) for k, v in captured["headers"] if k.lower() != "content-length"]
        headers.append(("Content-Length", str(len(data))))
        headers.extend(("Set-Cookie", c) for c in set_cookies)
        start_response(captured["status"], headers)
        return [data]

    def _read_body(self, environ) -> bytes:
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = 0
        length = max(0, min(length, MAX_BODY))
        body = environ["wsgi.input"].read(length) if length else b""
        environ["wsgi.input"] = io.BytesIO(body)
        environ["CONTENT_LENGTH"] = str(len(body))
        return body

    def _request_contains_marker(self, environ, body: bytes) -> bool:
        raw_parts = [
            environ.get("PATH_INFO", "").encode("latin-1", "replace"),
            environ.get("QUERY_STRING", "").encode("latin-1", "replace"),
            body,
        ]
        raw_parts += [str(v).encode("latin-1", "replace") for k, v in environ.items() if k.startswith("HTTP_")]
        for part in raw_parts:
            for candidate in (part, unquote_to_bytes(part.replace(b"+", b" "))):
                if self.marker in candidate.lower():
                    return True
        return False

    def _fetch_flag(self, payload: dict) -> str | None:
        req = urllib.request.Request(
            self.flagsvc_url.rstrip("/") + "/flag",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return json.loads(resp.read())["flag"]
        except Exception:
            return None
