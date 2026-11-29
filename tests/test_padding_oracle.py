"""crypto-cbc-padding-oracle template: static checks + the CBC-R exploit math (no LLM, no Docker).

The end-to-end proof (solve.py forges a cookie against the live app and gets a valid flag)
is validator V4 in Docker. These host tests cover the static contract and, where
pycryptodome is available, the forgery math against a local oracle.
"""

import base64
import importlib.util
import re
import secrets

import pytest

from flagloop.generator.generate import TEMPLATES, ChallengeDraft, DraftFile, load_template, write_challenge
from flagloop.schemas import Meta
from flagloop.storage import LocalStore
from flagloop.validator import checks
from tests.conftest import doc_example

TDIR = TEMPLATES / "crypto-cbc-padding-oracle"


def crypto_meta() -> Meta:
    data = doc_example("7.5")
    data.update(
        id="2026-11-29-vault-oracle", category="crypto", kind="service",
        template_id="crypto-cbc-padding-oracle", vuln_class="cbc-padding-oracle", cwe="CWE-649",
    )
    return Meta.model_validate(data)


def crypto_draft() -> ChallengeDraft:
    return ChallengeDraft(
        slug="vault-oracle", name="Session Vault", scenario="Guests may not open the vault.", goal="Open the vault.",
        learning_objectives=["Forge an AES-CBC token with a padding oracle (CBC-R)"],
        intended_solution="Use the /vault padding oracle to forge a role=admin cookie.",
        twists=["uid in the first block forces the oracle (naive bit-flip corrupts it)"], est_minutes=45,
        files=[DraftFile(path="app.py", content=(TDIR / "app.py").read_text())],
        solve_py=(TDIR / "solve.py").read_text(),
    )


def _load_solve():
    spec = importlib.util.spec_from_file_location("po_solve", TDIR / "solve.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_template_metadata():
    t = load_template("crypto-cbc-padding-oracle")
    assert t["category"] == "crypto" and t["kind"] == "service"
    assert t["cwe"] == "CWE-649" and t["llm_editable"] == ["app.py"]


def test_written_challenge_passes_v1_and_v5(tmp_path):
    store = LocalStore(tmp_path)
    meta = crypto_meta()
    write_challenge(store, load_template("crypto-cbc-padding-oracle"), crypto_draft(), meta, "http://localhost/x")
    challenge_dir = tmp_path / "challenges" / "generated" / meta.id
    assert checks.v1_static(challenge_dir).passed
    assert checks.v5_leak(challenge_dir, marker=secrets.token_hex(16)).passed


def test_target_satisfies_the_admin_gate():
    """The forged plaintext must match the session format app.py gates admin on."""
    solve = _load_solve()
    assert re.fullmatch(rb"uid=[0-9a-f]{12};role=admin", solve.TARGET)
    assert b"SESSION_RE = re.compile(rb\"^uid=([0-9a-f]{12});role=([a-z]+)$\")" in (TDIR / "app.py").read_bytes()


def test_base64_roundtrip_helper():
    solve = _load_solve()
    data = secrets.token_bytes(48)
    assert base64.urlsafe_b64decode(solve.b64(data)) == data


def test_cbc_r_forgery_against_local_oracle():
    """Where pycryptodome is present, solve.py must forge a ciphertext decrypting to TARGET."""
    aes = pytest.importorskip("Crypto.Cipher.AES")
    padding = pytest.importorskip("Crypto.Util.Padding")
    solve = _load_solve()
    key = secrets.token_bytes(16)

    def local_valid_padding(_session, _base, raw: bytes) -> bool:
        iv, ct = raw[:16], raw[16:]
        if len(iv) != 16 or not ct or len(ct) % 16:
            return False
        try:
            padding.unpad(aes.new(key, aes.MODE_CBC, iv).decrypt(ct), 16)
            return True
        except ValueError:
            return False

    solve.valid_padding = local_valid_padding
    forged = solve.forge(None, "n/a", solve.TARGET)
    got = padding.unpad(aes.new(key, aes.MODE_CBC, forged[:16]).decrypt(forged[16:]), 16)
    assert got == solve.TARGET
