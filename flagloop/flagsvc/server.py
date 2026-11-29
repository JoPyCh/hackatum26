"""flagsvc HTTP server (PROJECT.md §7.2). Runs as a trusted container in `ctf-internal`.

    POST /flag   {"challenge_id": "...", "key": "<FLAGSVC_KEY>", "launch_token": "..." | null, "conn_id": "c..." | null}
              → {"flag": "flagloop{...}", "actor": "u7"}      (403 if the key doesn't match the challenge)
    GET  /health → "ok"

Env: FLAGLOOP_FLAG_SECRET, FLAGLOOP_LAUNCH_SECRET, FLAGSVC_LOG (default /data/flags.jsonl), FLAGSVC_PORT.
Stdlib only, so the image needs nothing but python:3.12-slim.
"""

import hmac
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import counts, flags, tokens

MAX_BODY = 4096


def resolve_actor(launch_secret: bytes, challenge_id: str, launch_token: str | None, conn_id: str | None) -> str | None:
    if launch_token:
        user_ref = tokens.verify(launch_secret, launch_token, challenge_id)
        if user_ref:
            return user_ref
    if conn_id and flags.CONN_ACTOR_RE.match(conn_id):
        return conn_id
    return None


def make_handler(flag_secret: bytes, launch_secret: bytes, log_path: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict | str) -> None:
            data = (json.dumps(body) if isinstance(body, dict) else body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json" if isinstance(body, dict) else "text/plain")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, "ok")
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path != "/flag":
                self._send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                self._send(400, {"error": "bad body"})
                return
            try:
                req = json.loads(self.rfile.read(length))
                challenge_id = str(req["challenge_id"])
            except (ValueError, KeyError, TypeError):
                self._send(400, {"error": "bad json"})
                return
            if not flags.CHALLENGE_ID_RE.match(challenge_id):
                self._send(400, {"error": "bad challenge id"})
                return
            if not hmac.compare_digest(str(req.get("key", "")), flags.challenge_key(flag_secret, challenge_id)):
                self._send(403, {"error": "bad key"})
                return
            actor = resolve_actor(launch_secret, challenge_id, req.get("launch_token"), req.get("conn_id"))
            if actor is None:
                self._send(400, {"error": "no valid actor"})
                return
            now = int(time.time())
            flag = flags.mint(flag_secret, challenge_id, actor, now=now)
            counts.record(log_path, challenge_id, actor, now)
            self._send(200, {"flag": flag, "actor": actor})

        def log_message(self, fmt: str, *args: object) -> None:
            pass  # never log request bodies or flags

    return Handler


def main() -> None:
    flag_secret = os.environ["FLAGLOOP_FLAG_SECRET"].encode()
    launch_secret = os.environ["FLAGLOOP_LAUNCH_SECRET"].encode()
    log_path = Path(os.environ.get("FLAGSVC_LOG", "/data/flags.jsonl"))
    port = int(os.environ.get("FLAGSVC_PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(flag_secret, launch_secret, log_path))
    server.serve_forever()


if __name__ == "__main__":
    main()
