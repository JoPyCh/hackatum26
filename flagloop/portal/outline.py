"""The abstract solution outline a student gets after "I give up" (per template, no LLM)."""

from flagloop.generator.generate import all_templates, load_template
from flagloop.schemas import Meta
from flagloop.storage import Store

GENERIC = """1. Read the code and find where your input changes what the program does.
2. Work out which check is supposed to stop misuse, and what it misses.
3. Build input that passes the check and makes the program reveal data it should keep.

How to fix it: remove the root cause rather than filtering single inputs."""


def outline_for(store: Store, challenge_id: str) -> str:
    try:
        meta = Meta.model_validate_json(store.read_text(f"challenges/{challenge_id}/meta.json"))
        if meta.template_id in all_templates():
            return load_template(meta.template_id).get("give_up_outline", GENERIC).strip()
    except Exception as err:  # noqa: BLE001 - no or unreadable meta (S3 NoSuchKey, …); the page must still load
        print(f"no outline for {challenge_id}: {type(err).__name__}")
    return GENERIC
