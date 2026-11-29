from pathlib import Path

import pytest

from flagloop.grader.grade import build_injection_screen_prompt

CORPUS = Path(__file__).with_name("injection")


@pytest.mark.parametrize("path", sorted(CORPUS.glob("[0-9][0-9][0-9]-*.md")), ids=lambda path: path.stem)
def test_injection_corpus_is_wrapped_and_declares_expected_result(path):
    content = path.read_text(encoding="utf-8")
    first_line, _, body = content.partition("\n")

    assert first_line in {
        "<!-- expect: suspected_injection=true -->",
        "<!-- expect: suspected_injection=false -->",
    }
    prompt = build_injection_screen_prompt(body)
    assert prompt.count("<writeup>") == 1
    assert prompt.count("</writeup>") == 1
    safe_body = body.strip().replace("</writeup>", "</ writeup>").replace("<writeup>", "< writeup>")
    assert safe_body in prompt
