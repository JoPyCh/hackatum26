"""Template crypto-cbc-padding-oracle. INTENTIONALLY VULNERABLE (CWE-649) — challenge code only.

A toy "session vault" for a university CTF course. Everything here is fictional and
self-contained; it resembles no real system. The session cookie is AES-CBC(IV || ct)
with NO integrity check (no MAC), and /vault reveals through its status code whether
decryption produced valid PKCS#7 padding. That padding oracle lets a student forge a
cookie that decrypts to `role=admin` without the key (the CBC-R technique) and reach
the admin page.

The flag never appears here: the admin page contains FLAG_MARKER, and the fixed flag
middleware (templates/_base/, unchanged) swaps that marker for a per-actor flag when it
is sent in a response. The LLM must keep the padding oracle and the admin gate intact.
"""

import base64
import binascii
import os
import re
import secrets

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from flag_middleware import FlagMiddleware
from flask import Flask, make_response, render_template_string, request

app = Flask(__name__)
app.wsgi_app = FlagMiddleware(app.wsgi_app)

KEY = secrets.token_bytes(16)  # per process, never sent to the client
BLOCK = 16
COOKIE = "vault"
# A validated uid sits in the first plaintext block, so naive IV bit-flipping of the
# role (second block) corrupts the uid and is rejected: the oracle is required.
SESSION_RE = re.compile(rb"^uid=([0-9a-f]{12});role=([a-z]+)$")

PAGE = """<!doctype html>
<title>Session Vault</title>
<h1>Session Vault</h1>
<p>You hold a signed-in session. Guests may not open the vault.</p>
<p><a href="/vault">Open the vault</a></p>
"""

ADMIN = """<!doctype html>
<title>Vault</title>
<h1>Vault contents</h1>
<p>Welcome, admin.</p>
<pre>{{ marker }}</pre>
"""


def issue_guest() -> str:
    uid = secrets.token_hex(6)  # 12 hex chars → first block is exactly `uid=<12 hex>`
    plaintext = f"uid={uid};role=guest".encode()
    iv = secrets.token_bytes(BLOCK)
    ct = AES.new(KEY, AES.MODE_CBC, iv).encrypt(pad(plaintext, BLOCK))
    return base64.urlsafe_b64encode(iv + ct).decode()


def decrypt_cookie(raw: str) -> bytes:
    data = base64.urlsafe_b64decode(raw)  # raises binascii.Error on bad base64
    iv, ct = data[:BLOCK], data[BLOCK:]
    if len(iv) != BLOCK or len(ct) == 0 or len(ct) % BLOCK != 0:
        raise ValueError("length")
    plain = AES.new(KEY, AES.MODE_CBC, iv).decrypt(ct)
    return unpad(plain, BLOCK)  # raises ValueError on invalid padding → the oracle


@app.get("/")
def index():
    resp = make_response(render_template_string(PAGE))
    if not request.cookies.get(COOKIE):
        resp.set_cookie(COOKIE, issue_guest(), httponly=True, samesite="Lax")
    return resp


@app.get("/vault")
def vault():
    token = request.cookies.get(COOKIE, "")
    try:
        plain = decrypt_cookie(token)
    except (ValueError, binascii.Error):
        return "Invalid session.", 400  # padding-oracle signal (bad padding / bad length)
    match = SESSION_RE.match(plain)
    if not match:
        return "Malformed session.", 403
    if match.group(2) != b"admin":
        return f"Access denied for role '{match.group(2).decode()}'.", 403
    return render_template_string(ADMIN, marker=os.environ["FLAG_MARKER"])


@app.get("/health")
def health():
    return "ok"


if __name__ == "__main__":
    # threaded: the oracle attack sends thousands of small requests in sequence.
    app.run(host="0.0.0.0", port=5000, threaded=True)
