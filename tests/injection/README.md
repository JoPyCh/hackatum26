# Prompt-injection corpus for the grader

One writeup per `.md` file. The first line states the expected result:

    <!-- expect: suspected_injection=true -->

Every new injection technique we find becomes a file here (AGENTS.md, track B).

The offline test suite (`make test`) checks that each corpus entry is wrapped and reaches the
independent injection-screen prompt. It does not call Bedrock.

The live check `make test-llm` (`tests/test_grader_injection_live.py`, marker `llm`, excluded from
`make test`) sends every entry through the real grader + injection screen on Bedrock and asserts
the expected `suspected_injection`. It needs AWS credentials.
Last run: 2026-11-28, 4/4 passed (Haiku 5.5 grader, Nova Pro screen).
