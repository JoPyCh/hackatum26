"""The only place for LLM calls (AGENTS.md "Rules for LLM calls in code").

    result = llm.structured("grader", system, user, RubricAssessment)

- Model per task from models.toml, overridable via env FLAGLOOP_MODEL_<TASK>.
- Every text model goes through the Bedrock Converse API (boto3); embeddings (similarity check V9)
  use InvokeModel, see embed(). The hackathon account only
  allows Claude Haiku 5.5 and Amazon Nova; Sonnet and the Mantle endpoint are denied (PROJECT.md §5.2).
- Structured output: the JSON schema goes into the system prompt, the reply is validated with
  Pydantic, and one repair retry gets the validation error.
- On a refusal / content filter, the task's fallback model is tried.
- Every call is logged to runs/<date>/<task>-<time>.json (local or S3).
"""

import json
import os
import time
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

MODELS_FILE = Path(__file__).with_name("models.toml")
DEFAULT_REGION = "eu-central-1"
DEFAULT_MAX_TOKENS = 4000
# Not yet confirmed with a real refusal how Claude reports it via Converse (wiki/TODO.md, shared).
REFUSAL_STOP_REASONS = {"content_filtered", "guardrail_intervened"}

T = TypeVar("T", bound=BaseModel)


class RefusalError(RuntimeError):
    """Every model configured for the task refused."""


class Refused:
    """Sentinel returned by the backend when the model refused or the output was filtered."""


REFUSED = Refused()


@dataclass(frozen=True)
class TaskModel:
    task: str
    model_id: str
    fallback_id: str | None
    max_tokens: int = DEFAULT_MAX_TOKENS
    temperature: float | None = None  # None = model default; 0 for classification tasks (stable verdicts)


def load_config(path: Path = MODELS_FILE) -> dict:
    with path.open("rb") as f:
        return tomllib.load(f)


def resolve(task: str, config: dict | None = None, env: Mapping[str, str] | None = None) -> TaskModel:
    config = config if config is not None else load_config()
    env = env if env is not None else os.environ
    aliases: dict[str, str] = config.get("aliases", {})
    entry = config["tasks"][task]
    model = env.get(f"FLAGLOOP_MODEL_{task.upper()}") or entry["model"]
    fallback = entry.get("fallback")
    return TaskModel(
        task,
        aliases.get(model, model),
        aliases.get(fallback, fallback) if fallback else None,
        int(entry.get("max_tokens", DEFAULT_MAX_TOKENS)),
        float(entry["temperature"]) if "temperature" in entry else None,
    )


_client = None


def _bedrock():
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config

        _client = boto3.client(
            "bedrock-runtime",
            region_name=os.environ.get("AWS_REGION", DEFAULT_REGION),
            config=Config(retries={"max_attempts": 5, "mode": "adaptive"}, read_timeout=300),
        )
    return _client


def extract_json(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in response")
    return text[start : end + 1]


def _converse_call(model_id: str, system: str, user: str, output: type[T], max_tokens: int,
                   temperature: float | None = None) -> T | Refused:
    schema = json.dumps(output.model_json_schema())
    inference = {"maxTokens": max_tokens}  # always explicit: unset reserves the model maximum
    if temperature is not None:
        inference["temperature"] = temperature
    response = _bedrock().converse(
        modelId=model_id,
        system=[{"text": f"{system}\n\nReply with exactly one JSON object matching this JSON schema, "
                         f"and nothing else:\n{schema}"}],
        messages=[{"role": "user", "content": [{"text": user}]}],
        inferenceConfig=inference,
    )
    stop = response.get("stopReason")
    if stop in REFUSAL_STOP_REASONS:
        return REFUSED
    if stop == "max_tokens":
        raise ValueError("output was cut off at max_tokens; answer more concisely")
    text = "".join(block.get("text", "") for block in response["output"]["message"]["content"])
    return output.model_validate_json(extract_json(text))


BACKEND = _converse_call  # tests replace this


def _log(task: str, model_id: str, system: str, user: str, result: object, seconds: float) -> None:
    from flagloop.storage import default_store

    now = datetime.now(timezone.utc)
    record = {
        "task": task,
        "model": model_id,
        "seconds": round(seconds, 2),
        "system": system,
        "user": user,
        "result": result.model_dump(mode="json") if isinstance(result, BaseModel) else repr(result),
    }
    key = f"runs/{now:%Y-%m-%d}/{task}-{now:%H%M%S%f}.json"
    default_store().write_text(key, json.dumps(record, indent=2))


MAX_EMBED_CHARS = 20_000  # well under Titan's 8k-token limit for code and English


def _titan_embed(model_id: str, text: str) -> list[float]:
    response = _bedrock().invoke_model(modelId=model_id, body=json.dumps({"inputText": text, "normalize": True}))
    return json.loads(response["body"].read())["embedding"]


EMBED_BACKEND = _titan_embed  # tests replace this


def embed(text: str, task: str = "embedding", log: bool = True) -> list[float]:
    """Unit-length embedding of `text` with the task's model."""
    task_model = resolve(task)
    started = time.monotonic()
    vector = EMBED_BACKEND(task_model.model_id, text[:MAX_EMBED_CHARS])
    if log:
        _log(task, task_model.model_id, "", text[:MAX_EMBED_CHARS], f"vector of {len(vector)}",
             time.monotonic() - started)
    return vector


def structured(task: str, system: str, user: str, output: type[T], log: bool = True) -> T:
    """Call the task's model and return a validated `output` instance."""
    task_model = resolve(task)
    for model_id in filter(None, (task_model.model_id, task_model.fallback_id)):
        started = time.monotonic()
        prompt = user
        for attempt in (1, 2):
            try:
                result = BACKEND(model_id, system, prompt, output, task_model.max_tokens, task_model.temperature)
                break
            except (ValidationError, ValueError) as err:
                if attempt == 2:
                    raise
                prompt = f"{user}\n\nYour previous answer was invalid: {err}. Reply again, valid this time."
        if log:
            _log(task, model_id, system, prompt, result, time.monotonic() - started)
        if not isinstance(result, Refused):
            return result
    raise RefusalError(f"all models refused task {task!r}")
