"""Daily Lambda: collect portal results, recommend the next lesson, and trigger generation."""

import json
import os
from datetime import date
from pathlib import Path

import boto3
from pydantic import Field, model_validator

from flagloop import llm
from flagloop.adapter.rules import recommend
from flagloop.grader.report import FlagCounts, PortalStats, build_report
from flagloop.portal.repo import DynamoRepo
from flagloop.schemas import DailyReport, Grade, Meta
from flagloop.schemas.base import Strict
from flagloop.schemas.challenge import CHALLENGE_ID_PATTERN
from flagloop.storage import default_store

PROMPTS = Path(__file__).with_name("prompts")


class Rationale(Strict):
    rationale: str = Field(min_length=1, max_length=1000)


class TeacherSummary(Strict):
    summary: str = Field(min_length=1, max_length=2000)


class AdapterJob(Strict):
    """The scheduler selects the newest live challenge; a report-only request names its challenge."""

    challenge_id: str | None = Field(default=None, pattern=CHALLENGE_ID_PATTERN, max_length=64)
    week_topic: str | None = Field(default=None, max_length=120)
    report_only: bool = False

    @model_validator(mode="after")
    def validate_report_target(self):
        if self.report_only and self.challenge_id is None:
            raise ValueError("A report-only run requires a challenge ID.")
        return self


def summary_key(challenge_id: str) -> str:
    """Teacher summary lives next to the report, outside the DailyReport contract (§7.7)."""
    return f"reports/{challenge_id}.summary.json"


def newest_live(store, challenge_ids: list[str]) -> str:
    """Newest by (meta.day, created_at). Not by id: fast-forward runs several days on one date,
    and ids on the same date differ only by slug."""
    def age(cid: str) -> tuple:
        try:
            meta = Meta.model_validate_json(store.read_text(f"challenges/{cid}/meta.json"))
            return (meta.day, meta.generation.created_at.timestamp())
        except (FileNotFoundError, ValueError):
            return (-1, 0.0)
    return max(challenge_ids, key=age)


def _teacher_summary(report: DailyReport) -> str | None:
    """LLM summary of knowledge gaps for the dashboard (§9). Optional: never blocks the daily loop."""
    system = (PROMPTS / "teacher_summary.md").read_text(encoding="utf-8")
    user = f"<report>\n{report.model_dump_json(exclude={'recommendation'})}\n</report>"
    try:
        return llm.structured("report", system, user, TeacherSummary).summary
    except Exception as exc:  # noqa: BLE001 - a missing summary must not stop day N+1
        print(f"teacher summary failed: {type(exc).__name__}: {exc}")
        return None


def _invoke_generator(payload: dict) -> bool:
    function_name = os.environ.get("FLAGLOOP_GENERATOR_FUNCTION")
    if not function_name:
        return False
    client = boto3.client("lambda", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
    response = client.invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    if response.get("StatusCode") != 202:
        raise RuntimeError("Generator Lambda did not accept the recommendation.")
    return True


def handler(event: dict, context: object) -> dict:
    """Create the report and recommendation for the selected challenge."""
    job = AdapterJob.model_validate(event)
    store = default_store()
    repo = DynamoRepo.from_env()

    challenge_id = job.challenge_id
    if challenge_id is None:
        live = repo.challenges("live")
        if not live:
            return {"skipped": "no live challenge", "generator_queued": False}
        challenge_id = newest_live(store, [c.id for c in live])
    challenge = repo.challenge(challenge_id)
    if challenge is None:
        raise KeyError(f"unknown challenge: {challenge_id}")
    meta = Meta.model_validate_json(store.read_text(f"challenges/{challenge_id}/meta.json"))
    grades = [Grade.model_validate_json(store.read_text(key)) for key in store.list(f"grades/{challenge_id}/")]
    stats = repo.challenge_stats(challenge_id)
    report = build_report(
        challenge_id,
        meta.date,
        grades,
        PortalStats(
            participants=stats["participants"],
            solves=stats["solves"],
            hints_unlocked=repo.hint_unlock_count(challenge_id),
            foreign_flags=stats["foreign_flags"],
        ),
        FlagCounts(**repo.flag_counts(challenge_id)),
    )

    history: list[tuple[str, DailyReport]] = []
    for key in store.list("reports/"):
        if key.endswith(".summary.json"):
            continue
        previous = DailyReport.model_validate_json(store.read_text(key))
        if previous.challenge_id == challenge_id:
            continue
        try:
            previous_meta = Meta.model_validate_json(
                store.read_text(f"challenges/{previous.challenge_id}/meta.json")
            )
        except (FileNotFoundError, ValueError):
            continue
        history.append((previous_meta.vuln_class, previous))
    history.sort(key=lambda entry: entry[1].date)
    history.append((meta.vuln_class, report))

    recommendation = recommend(meta.category, history, week_topic=job.week_topic)
    report = report.model_copy(update={"recommendation": recommendation})
    report_key = f"reports/{challenge_id}.json"
    store.write_text(report_key, report.model_dump_json(indent=2))
    summary = _teacher_summary(report)
    if summary is not None:
        store.write_text(summary_key(challenge_id), json.dumps({"challenge_id": challenge_id, "summary": summary}))

    result = {"report": report_key, "recommendation": recommendation.model_dump(mode="json"),
              "generator_queued": False}
    if job.report_only:
        return result

    system = (PROMPTS / "rationale.md").read_text(encoding="utf-8")
    user = f"Report:\n{report.model_dump_json()}\n\nRecommendation:\n{recommendation.model_dump_json()}"
    rationale = llm.structured("adapter_rationale", system, user, Rationale).rationale
    payload = {
        "category": meta.category,
        "recommendation": recommendation.model_dump(mode="json"),
        "rationale": rationale,
        "day": meta.day + 1,
        "last_challenge_id": challenge_id,  # the generator builds the next difficulty on this one's
    }
    result["generator_queued"] = _invoke_generator(payload)
    return result
