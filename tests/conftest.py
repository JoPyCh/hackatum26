import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PROJECT_MD = ROOT / "wiki" / "PROJECT.md"


def doc_example(section: str):
    """First ```json / ```yaml block under '### <section>' in wiki/PROJECT.md, parsed."""
    text = PROJECT_MD.read_text(encoding="utf-8")
    start = text.index(f"### {section}")
    m = re.compile(r"```(json|yaml)\n(.*?)```", re.S).search(text, start)
    assert m, f"no example under {section}"
    return json.loads(m.group(2)) if m.group(1) == "json" else yaml.safe_load(m.group(2))


@pytest.fixture(autouse=True)
def no_live_embeddings(monkeypatch):
    """`make test` has no network: V9's embedding layer fails open unless a test fakes it."""
    from flagloop import llm

    def unavailable(model_id, text):
        raise RuntimeError("no Bedrock in tests")

    monkeypatch.setattr(llm, "EMBED_BACKEND", unavailable)


@pytest.fixture
def middleware_module():
    path = ROOT / "flagloop" / "generator" / "templates" / "_base" / "flag_middleware.py"
    spec = importlib.util.spec_from_file_location("flag_middleware", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
