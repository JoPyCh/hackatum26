"""Flag middleware (PROJECT.md §7.2), tested with a bare WSGI app — no Flask, no network."""

import io

MARKER = "f3a9c0d2b7e14a6f8c5d2e1b0a9f7c6d"
FLAG = "flagloop{1abcd2_u7_0123456789abcdef}"


def wsgi_app(body: bytes):
    def app(environ, start_response):
        start_response("200 OK", [("Content-Type", "text/html"), ("Content-Length", str(len(body)))])
        return [body]

    return app


def call(mw, path="/", query="", cookie="", body=b""):
    environ = {
        "REQUEST_METHOD": "POST" if body else "GET",
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": io.BytesIO(body),
    }
    if cookie:
        environ["HTTP_COOKIE"] = cookie
    seen = {}

    def start_response(status, headers, exc_info=None):
        seen["status"], seen["headers"] = status, headers

    out = b"".join(mw(environ, start_response))
    return out, dict((k, v) for k, v in seen["headers"] if k != "Set-Cookie"), \
        [v for k, v in seen["headers"] if k == "Set-Cookie"]


def make(middleware_module, body, fetch=None):
    calls = []

    def fake_fetch(payload):
        calls.append(payload)
        return FLAG

    mw = middleware_module.FlagMiddleware(
        wsgi_app(body), marker=MARKER, challenge_id="2026-11-28-x", flagsvc_url="http://x", fetch=fetch or fake_fetch,
        key="k3y",
    )
    return mw, calls


def test_marker_is_replaced_and_content_length_fixed(middleware_module):
    mw, calls = make(middleware_module, f"<li>Admin note: {MARKER}</li><p>{MARKER}</p>".encode())
    out, headers, _ = call(mw)
    assert MARKER.encode() not in out
    assert out.count(FLAG.encode()) == 2
    assert headers["Content-Length"] == str(len(out))
    assert len(calls) == 1  # one flagsvc call per response


def test_no_marker_no_flagsvc_call(middleware_module):
    mw, calls = make(middleware_module, b"<p>nothing here</p>")
    out, _, _ = call(mw)
    assert out == b"<p>nothing here</p>" and calls == []


def test_reflection_guard(middleware_module):
    mw, calls = make(middleware_module, f"you searched for {MARKER}".encode())
    for kwargs in ({"query": f"q={MARKER}"}, {"query": f"q={MARKER.upper()}"}, {"body": f"q={MARKER}".encode()},
                   {"path": f"/search/{MARKER}"}, {"query": "q=" + "".join(f"%{ord(c):02x}" for c in MARKER)}):
        out, _, _ = call(mw, **kwargs)
        assert FLAG.encode() not in out
    assert calls == []


def test_request_body_is_restored_for_the_app(middleware_module):
    seen = {}

    def app(environ, start_response):
        seen["body"] = environ["wsgi.input"].read()
        start_response("200 OK", [])
        return [b"ok"]

    mw = middleware_module.FlagMiddleware(app, marker=MARKER, challenge_id="c", fetch=lambda p: FLAG)
    call(mw, body=b"q=books")
    assert seen["body"] == b"q=books"


def test_flagsvc_failure_never_leaks_marker(middleware_module):
    mw, _ = make(middleware_module, f"note: {MARKER}".encode(), fetch=lambda p: None)
    out, _, _ = call(mw)
    assert MARKER.encode() not in out and middleware_module.UNAVAILABLE in out


def test_invalid_flag_from_flagsvc_is_not_inserted(middleware_module):
    mw, _ = make(middleware_module, f"note: {MARKER}".encode(), fetch=lambda p: "<script>")
    out, _, _ = call(mw)
    assert b"<script>" not in out and MARKER.encode() not in out


def test_launch_param_becomes_cookie_and_is_sent_to_flagsvc(middleware_module):
    mw, calls = make(middleware_module, MARKER.encode())
    _, _, cookies = call(mw, query="flagloop_launch=abc.def123")
    assert any(c.startswith("flagloop_launch=abc.def123;") for c in cookies)
    assert any(c.startswith("flagloop_conn=c") for c in cookies)
    assert calls[0]["launch_token"] == "abc.def123"
    assert calls[0]["conn_id"].startswith("c")


def test_existing_cookies_are_reused(middleware_module):
    mw, calls = make(middleware_module, MARKER.encode())
    _, _, cookies = call(mw, cookie="flagloop_launch=tok.123; flagloop_conn=cabc123")
    assert cookies == []
    assert calls[0] == {"challenge_id": "2026-11-28-x", "key": "k3y", "launch_token": "tok.123", "conn_id": "cabc123"}
