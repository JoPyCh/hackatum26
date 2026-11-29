"""Portal state. MemoryRepo for local dev and tests; DynamoRepo for AWS (PROJECT.md §5.1)."""

import hashlib
import os
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

import boto3
from boto3.dynamodb.conditions import Attr, Key

from flagloop.flagsvc.flags import SubmissionResult
from flagloop.schemas import Grade


@dataclass
class User:
    user_ref: str  # pseudonymous, "u…" (used in flags and launch tokens)
    name: str
    role: Literal["student", "teacher"]


@dataclass
class Challenge:
    id: str
    name: str
    description: str
    connection_info: str
    status: str  # ChallengeStatus
    hints: list[str] = field(default_factory=list)
    rationale: str = ""  # why this challenge today (meta.json, §3 Transparency)
    tier: str = ""  # "easy" | "medium" | "hard"; "" for challenges generated before tiers
    deadline_at: int | None = None  # UTC Unix seconds, when a deadline has been set
    approved_for_deploy: bool = False


@dataclass
class Writeup:
    """Write-up record; DynamoRepo keeps its body in S3 and may return text=None."""

    writeup_id: str
    user_ref: str
    challenge_id: str
    text: str | None
    grade: dict | None = None  # grade.json once graded
    wishes: str = ""  # "Feedback and wishes" part of the writeup; never graded
    created_at: int | None = None  # UTC Unix seconds; None for writeups from before 2026-11-28 evening
    has_solve: bool = False  # the student attached a solve.py (stored at solutions/<cid>/<wid>.py)


class Repo(Protocol):
    def user_by_token(self, token: str) -> User | None: ...
    def challenges(self, status: str | None = None) -> list[Challenge]: ...
    def challenge(self, challenge_id: str) -> Challenge | None: ...
    def set_status(self, challenge_id: str, status: str) -> None: ...
    def transition_deployment(self, challenge_id: str, *, expected_status: str,
                              expected_approved: bool, status: str, approved: bool) -> bool: ...
    def set_end_time(self, challenge_id: str, ended_at: int | None) -> None: ...
    def record_submission(self, user_ref: str, challenge_id: str, result: SubmissionResult) -> None: ...
    def record_participation(self, user_ref: str, challenge_id: str) -> None: ...
    def reserve_flag_attempt(self, user_ref: str, challenge_id: str, limit: int, window_seconds: int) -> bool: ...
    def recent_submissions(self, user_ref: str, challenge_id: str, seconds: int) -> int: ...
    def has_solved(self, user_ref: str, challenge_id: str) -> bool: ...
    def has_foreign_flag(self, user_ref: str, challenge_id: str) -> bool: ...
    def hints_unlocked(self, user_ref: str, challenge_id: str) -> int: ...
    def unlock_hint(self, user_ref: str, challenge_id: str, hint_index: int) -> bool: ...
    def save_writeup(self, writeup: Writeup) -> None: ...
    def attach_grade(self, challenge_id: str, writeup_id: str, grade: dict | Grade) -> None: ...
    def learning_profile(self, user_ref: str) -> dict: ...
    def writeups(self, challenge_id: str, user_ref: str | None = None) -> list[Writeup]: ...
    def flag_counts(self, challenge_id: str) -> dict[str, int]: ...
    def challenge_stats(self, challenge_id: str) -> dict[str, int]: ...
    def hint_unlock_count(self, challenge_id: str) -> int: ...
    def give_up(self, user_ref: str, challenge_id: str) -> None: ...
    def has_given_up(self, user_ref: str, challenge_id: str) -> bool: ...
    def give_up_count(self, challenge_id: str) -> int: ...
    def submission_log(self, user_ref: str, challenge_id: str) -> list[tuple[int, str]]: ...


class MemoryRepo:
    def __init__(self) -> None:
        self.tokens: dict[str, User] = {}
        self._challenges: dict[str, Challenge] = {}
        self._end_times: dict[str, int] = {}
        self._challenge_lock = threading.Lock()
        self.submissions: list[tuple[float, str, str, SubmissionResult]] = []
        self._writeups: list[Writeup] = []
        self._flag_counts: dict[str, dict[str, int]] = {}
        self._rate_attempts: dict[tuple[str, str], list[int]] = {}
        self._rate_lock = threading.Lock()
        self._hints: dict[tuple[str, str], int] = {}
        self._hint_totals: dict[str, int] = {}
        self._participants: set[tuple[str, str]] = set()
        self._gave_up: set[tuple[str, str]] = set()
        self._assessments: dict[str, list[Grade]] = {}

    @classmethod
    def demo(cls) -> "MemoryRepo":
        repo = cls()
        repo.tokens = {
            "demo-alice": User("u1", "alice", "student"),
            "demo-bob": User("u2", "bob", "student"),
            "demo-teacher": User("u99", "teacher", "teacher"),
        }
        repo._challenges["2026-11-28-sqli-bookstore"] = Challenge(
            id="2026-11-28-sqli-bookstore",
            name="Bookstore Search",
            description="Our new bookstore has a search function. The admin swears\nthat nobody can read the admin notes.",
            connection_info="http://localhost:5000",
            status="live",
            hints=["What happens to your input before it reaches the database?"],
            rationale="Day 1 of the web track: SQL injection, the classic first step.",
        )
        return repo

    def user_by_token(self, token: str) -> User | None:
        return self.tokens.get(token)

    def challenges(self, status: str | None = None) -> list[Challenge]:
        return [self._apply_end_time(c) for c in self._challenges.values() if status is None or c.status == status]

    def challenge(self, challenge_id: str) -> Challenge | None:
        challenge = self._challenges.get(challenge_id)
        return self._apply_end_time(challenge) if challenge is not None else None

    def _apply_end_time(self, challenge: Challenge) -> Challenge:
        ended_at = self._end_times.get(challenge.id)
        if challenge.status == "stopped" and ended_at is not None:
            return replace(challenge, deadline_at=ended_at)
        return challenge

    def set_end_time(self, challenge_id: str, ended_at: int | None) -> None:
        if ended_at is None:
            self._end_times.pop(challenge_id, None)
        else:
            self._end_times[challenge_id] = ended_at

    def set_status(self, challenge_id: str, status: str) -> None:
        with self._challenge_lock:
            self._challenges[challenge_id].status = status

    def transition_deployment(self, challenge_id: str, *, expected_status: str,
                              expected_approved: bool, status: str, approved: bool) -> bool:
        with self._challenge_lock:
            challenge = self._challenges.get(challenge_id)
            if (challenge is None or challenge.status != expected_status
                    or challenge.approved_for_deploy != expected_approved):
                return False
            challenge.status = status
            challenge.approved_for_deploy = approved
            return True

    def record_submission(self, user_ref: str, challenge_id: str, result: SubmissionResult) -> None:
        self.submissions.append((time.time(), user_ref, challenge_id, result))
        self._participants.add((user_ref, challenge_id))

    def record_participation(self, user_ref: str, challenge_id: str) -> None:
        self._participants.add((user_ref, challenge_id))

    def reserve_flag_attempt(self, user_ref: str, challenge_id: str, limit: int, window_seconds: int) -> bool:
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be positive")
        now_ns = time.time_ns()
        cutoff_ns = now_ns - window_seconds * 1_000_000_000
        key = (user_ref, challenge_id)
        with self._rate_lock:
            active = [stamp for stamp in self._rate_attempts.get(key, []) if stamp >= cutoff_ns]
            if len(active) >= limit:
                self._rate_attempts[key] = active
                return False
            active.append(now_ns)
            self._rate_attempts[key] = active
            return True

    def recent_submissions(self, user_ref: str, challenge_id: str, seconds: int) -> int:
        cutoff = time.time() - seconds
        return sum(1 for t, u, c, _ in self.submissions if t >= cutoff and u == user_ref and c == challenge_id)

    def has_solved(self, user_ref: str, challenge_id: str) -> bool:
        return any(u == user_ref and c == challenge_id and r == "solved" for _, u, c, r in self.submissions)

    def submission_log(self, user_ref: str, challenge_id: str) -> list[tuple[int, str]]:
        """(UTC Unix seconds, result) of this user's flag submissions, oldest first."""
        return [(int(t), r) for t, u, c, r in self.submissions if u == user_ref and c == challenge_id]

    def has_foreign_flag(self, user_ref: str, challenge_id: str) -> bool:
        return any(u == user_ref and c == challenge_id and r == "foreign" for _, u, c, r in self.submissions)

    def hints_unlocked(self, user_ref: str, challenge_id: str) -> int:
        return self._hints.get((user_ref, challenge_id), 0)

    def unlock_hint(self, user_ref: str, challenge_id: str, hint_index: int) -> bool:
        if hint_index < 1:
            return False
        key = (user_ref, challenge_id)
        with self._rate_lock:
            current = self._hints.get(key, 0)
            if hint_index != current + 1:
                return False
            self._hints[key] = hint_index
            self._hint_totals[challenge_id] = self._hint_totals.get(challenge_id, 0) + 1
            return True

    def save_writeup(self, writeup: Writeup) -> None:
        self._writeups.append(writeup)

    def attach_grade(self, challenge_id: str, writeup_id: str, grade: dict | Grade) -> None:
        grade_model = grade if isinstance(grade, Grade) else Grade.model_validate(grade)
        grade_data = grade_model.model_dump(mode="json")
        for writeup in self._writeups:
            if writeup.challenge_id == challenge_id and writeup.writeup_id == writeup_id:
                writeup.grade = grade_data
                assessments = self._assessments.setdefault(grade_model.user, [])
                assessments[:] = [g for g in assessments if g.writeup_id != grade_model.writeup_id]
                assessments.append(grade_model)
                return
        raise KeyError(writeup_id)

    def learning_profile(self, user_ref: str) -> dict:
        grades = self._assessments.get(user_ref, [])
        usable = [grade for grade in grades if not grade.suspected_injection]
        criteria = ("root_cause", "exploitation", "impact", "mitigation", "clarity")
        return {
            "assessments": len(grades),
            "reviewed_assessments": len(usable),
            "rubric_avg": {
                criterion: round(sum(getattr(g.scores, criterion) for g in usable) / len(usable), 1)
                if usable else 0.0
                for criterion in criteria
            },
            "misconceptions": sorted({m for g in usable for m in g.misconceptions}),
            "solves": sum(g.solved for g in grades),
        }

    def writeups(self, challenge_id: str, user_ref: str | None = None) -> list[Writeup]:
        return [w for w in self._writeups if w.challenge_id == challenge_id and user_ref in (None, w.user_ref)]

    def flag_counts(self, challenge_id: str) -> dict[str, int]:
        return self._flag_counts.get(challenge_id, {"flags_generated": 0, "flag_actors": 0})

    def challenge_stats(self, challenge_id: str) -> dict[str, int]:
        submissions = [(user, result) for _, user, cid, result in self.submissions if cid == challenge_id]
        return {
            "participants": len({user for user, cid in self._participants if cid == challenge_id} |
                                {user for user, _ in submissions}),
            "solves": len({user for user, result in submissions if result == "solved"}),
            "foreign_flags": sum(result == "foreign" for _, result in submissions),
        }

    def hint_unlock_count(self, challenge_id: str) -> int:
        return self._hint_totals.get(challenge_id, 0)

    def give_up(self, user_ref: str, challenge_id: str) -> None:
        self._gave_up.add((user_ref, challenge_id))

    def has_given_up(self, user_ref: str, challenge_id: str) -> bool:
        return (user_ref, challenge_id) in self._gave_up

    def give_up_count(self, challenge_id: str) -> int:
        return sum(cid == challenge_id for _, cid in self._gave_up)


class DynamoRepo:
    """Single-table portal repository. Challenge rows are portal summaries; S3 remains canonical."""

    CHALLENGES_PK = "CHALLENGES"

    def __init__(self, table) -> None:
        self.table = table

    @classmethod
    def from_env(cls) -> "DynamoRepo":
        """Build the repository from FLAGLOOP_TABLE and the Lambda/local AWS region."""
        table_name = os.environ.get("FLAGLOOP_TABLE")
        if not table_name:
            raise KeyError("missing setting FLAGLOOP_TABLE")
        region = os.environ.get("AWS_REGION", "eu-central-1")
        return cls(boto3.resource("dynamodb", region_name=region).Table(table_name))

    @staticmethod
    def user_partition_key(token: str) -> str:
        """Hash login tokens before using them in a DynamoDB key."""
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        return f"USER#{digest}"

    @staticmethod
    def _challenge_key(challenge_id: str) -> dict[str, str]:
        return {"pk": DynamoRepo.CHALLENGES_PK, "sk": f"CHAL#{challenge_id}"}

    def _query_all(self, partition_key: str, sort_prefix: str | None = None,
                   sort_from: str | None = None) -> list[dict]:
        condition = Key("pk").eq(partition_key)
        if sort_prefix is not None:
            condition &= Key("sk").begins_with(sort_prefix)
        if sort_from is not None:
            condition &= Key("sk").gte(sort_from)

        items: list[dict] = []
        args = {"KeyConditionExpression": condition}
        while True:
            response = self.table.query(**args, ConsistentRead=True)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            args["ExclusiveStartKey"] = last_key

    def upsert_user(self, token: str, user: User) -> None:
        """Create/update a login user; the bearer token itself is never stored."""
        self.table.put_item(Item={
            "pk": self.user_partition_key(token),
            "sk": "PROFILE",
            "user_ref": user.user_ref,
            "name": user.name,
            "role": user.role,
        })

    def user_by_token(self, token: str) -> User | None:
        item = self.table.get_item(
            Key={"pk": self.user_partition_key(token), "sk": "PROFILE"}, ConsistentRead=True,
        ).get("Item")
        if item is None:
            return None
        return User(user_ref=item["user_ref"], name=item["name"], role=item["role"])

    @staticmethod
    def _challenge_item(challenge: Challenge) -> dict:
        return {
            **DynamoRepo._challenge_key(challenge.id),
            "name": challenge.name,
            "description": challenge.description,
            "connection_info": challenge.connection_info,
            "status": challenge.status,
            "hints": list(challenge.hints),
            "rationale": challenge.rationale,
            "tier": challenge.tier,
        }

    @staticmethod
    def _challenge_from_item(item: dict) -> Challenge:
        return Challenge(
            id=item["sk"].removeprefix("CHAL#"),
            name=item["name"],
            description=item["description"],
            connection_info=item["connection_info"],
            status=item["status"],
            hints=list(item.get("hints", [])),
            rationale=item.get("rationale", ""),
            tier=item.get("tier", ""),
            deadline_at=int(item["deadline_at"]) if "deadline_at" in item else None,
            approved_for_deploy=item.get("approved_for_deploy", False),
        )

    def upsert_challenge(self, challenge: Challenge) -> None:
        """Create/update the portal-facing summary; challenge artifacts remain in S3."""
        item = self._challenge_item(challenge)
        key = {field: item.pop(field) for field in ("pk", "sk")}
        if challenge.deadline_at is not None:
            item["deadline_at"] = challenge.deadline_at
        item["approved_for_deploy"] = challenge.approved_for_deploy
        self.table.update_item(
            Key=key,
            UpdateExpression="SET " + ", ".join(f"#{field} = :{field}" for field in item),
            ExpressionAttributeNames={f"#{field}": field for field in item},
            ExpressionAttributeValues={f":{field}": value for field, value in item.items()},
        )

    def challenges(self, status: str | None = None) -> list[Challenge]:
        rows = [self._challenge_from_item(item)
                for item in self._query_all(self.CHALLENGES_PK, sort_prefix="CHAL#")]
        if any(challenge.status == "stopped" for challenge in rows) and status in (None, "stopped"):
            ended = {item["sk"].removeprefix("END#"): int(item["ended_at"])
                     for item in self._query_all(self.CHALLENGES_PK, sort_prefix="END#")}
            for challenge in rows:
                if challenge.status == "stopped" and challenge.id in ended:
                    challenge.deadline_at = ended[challenge.id]
        return [challenge for challenge in rows if status is None or challenge.status == status]

    def challenge(self, challenge_id: str) -> Challenge | None:
        item = self.table.get_item(Key=self._challenge_key(challenge_id), ConsistentRead=True).get("Item")
        if item is None:
            return None
        challenge = self._challenge_from_item(item)
        if challenge.status == "stopped":
            end = self.table.get_item(Key=self._end_key(challenge_id), ConsistentRead=True).get("Item")
            if end is not None:
                challenge.deadline_at = int(end["ended_at"])
        return challenge

    @staticmethod
    def _end_key(challenge_id: str) -> dict[str, str]:
        # Worker versions that replace the challenge summary leave this record intact.
        return {"pk": DynamoRepo.CHALLENGES_PK, "sk": f"END#{challenge_id}"}

    def set_end_time(self, challenge_id: str, ended_at: int | None) -> None:
        key = self._end_key(challenge_id)
        if ended_at is None:
            self.table.delete_item(Key=key)
        else:
            self.table.put_item(Item={**key, "ended_at": ended_at})

    def set_status(self, challenge_id: str, status: str) -> None:
        key = self._challenge_key(challenge_id)
        if self.table.get_item(Key=key, ConsistentRead=True).get("Item") is None:
            raise KeyError(challenge_id)
        self.table.update_item(
            Key=key,
            UpdateExpression="SET #status = :status",
            ExpressionAttributeNames={"#status": "status"},
            ExpressionAttributeValues={":status": status},
        )

    def transition_deployment(self, challenge_id: str, *, expected_status: str,
                              expected_approved: bool, status: str, approved: bool) -> bool:
        approval = Attr("approved_for_deploy")
        condition = approval.eq(expected_approved)
        if not expected_approved:
            condition |= approval.not_exists()
        try:
            self.table.update_item(
                Key=self._challenge_key(challenge_id),
                UpdateExpression="SET #status = :status, approved_for_deploy = :approved",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={":status": status, ":approved": approved},
                ConditionExpression=Attr("status").eq(expected_status) & condition,
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    @staticmethod
    def _submission_pk(user_ref: str, challenge_id: str) -> str:
        return f"SUB#{challenge_id}#{user_ref}"

    @staticmethod
    def _challenge_submission_pk(challenge_id: str) -> str:
        return f"SUBMISSIONS#{challenge_id}"

    def record_submission(self, user_ref: str, challenge_id: str, result: SubmissionResult) -> None:
        timestamp_ms = int(time.time() * 1000)
        sort_key = f"{timestamp_ms:013d}#{uuid.uuid4().hex}"
        attributes = {
            "sk": sort_key,
            "user_ref": user_ref,
            "challenge_id": challenge_id,
            "result": result,
            "timestamp_ms": timestamp_ms,
        }
        self.table.put_item(Item={**attributes, "pk": self._submission_pk(user_ref, challenge_id)})
        self.table.put_item(Item={**attributes, "pk": self._challenge_submission_pk(challenge_id)})

    def record_participation(self, user_ref: str, challenge_id: str) -> None:
        self.table.put_item(Item={
            "pk": self._challenge_submission_pk(challenge_id),
            "sk": f"VISIT#{user_ref}",
            "user_ref": user_ref,
            "challenge_id": challenge_id,
            "result": "visit",
        })

    @staticmethod
    def _rate_key(user_ref: str, challenge_id: str) -> dict[str, str]:
        return {"pk": f"RATE#{challenge_id}#{user_ref}", "sk": "WINDOW"}

    def reserve_flag_attempt(self, user_ref: str, challenge_id: str, limit: int, window_seconds: int) -> bool:
        """Atomically reserve one attempt in an exact rolling window using versioned CAS."""
        if limit < 1 or window_seconds < 1:
            raise ValueError("limit and window_seconds must be positive")
        key = self._rate_key(user_ref, challenge_id)
        conditional_failure = self.table.meta.client.exceptions.ConditionalCheckFailedException

        while True:
            current = self.table.get_item(Key=key, ConsistentRead=True).get("Item")
            now_ns = time.time_ns()
            cutoff_ns = now_ns - window_seconds * 1_000_000_000
            attempts = [] if current is None else [int(stamp) for stamp in current.get("attempts", [])]
            active = [stamp for stamp in attempts if stamp >= cutoff_ns]
            if len(active) >= limit:
                return False
            active.append(now_ns)

            item = {
                **key,
                "attempts": active,
                "version": 1 if current is None else int(current["version"]) + 1,
            }
            condition = Attr("pk").not_exists() if current is None else Attr("version").eq(current["version"])
            try:
                self.table.put_item(Item=item, ConditionExpression=condition)
                return True
            except conditional_failure:
                # Another invocation changed the attempt list; re-read and re-evaluate
                # against the exact cutoff for this retry before deciding.
                continue

    def recent_submissions(self, user_ref: str, challenge_id: str, seconds: int) -> int:
        cutoff_ms = int((time.time() - seconds) * 1000)
        return len(self._query_all(self._submission_pk(user_ref, challenge_id),
                                   sort_from=f"{cutoff_ms:013d}#"))

    def submission_log(self, user_ref: str, challenge_id: str) -> list[tuple[int, str]]:
        return [(int(item["timestamp_ms"]) // 1000, item["result"])
                for item in self._query_all(self._submission_pk(user_ref, challenge_id))]

    def has_solved(self, user_ref: str, challenge_id: str) -> bool:
        return any(item.get("result") == "solved"
                   for item in self._query_all(self._submission_pk(user_ref, challenge_id)))

    def has_foreign_flag(self, user_ref: str, challenge_id: str) -> bool:
        return any(item.get("result") == "foreign"
                   for item in self._query_all(self._submission_pk(user_ref, challenge_id)))

    def challenge_stats(self, challenge_id: str) -> dict[str, int]:
        rows = self._query_all(self._challenge_submission_pk(challenge_id))
        return {
            "participants": len({item["user_ref"] for item in rows}),
            "solves": len({item["user_ref"] for item in rows if item.get("result") == "solved"}),
            "foreign_flags": sum(item.get("result") == "foreign" for item in rows),
        }

    @staticmethod
    def _hint_key(user_ref: str, challenge_id: str) -> dict[str, str]:
        return {"pk": f"HINT#{challenge_id}#{user_ref}", "sk": "STATE"}

    def hints_unlocked(self, user_ref: str, challenge_id: str) -> int:
        item = self.table.get_item(Key=self._hint_key(user_ref, challenge_id), ConsistentRead=True).get("Item")
        return int(item.get("unlocked", 0)) if item else 0

    def unlock_hint(self, user_ref: str, challenge_id: str, hint_index: int) -> bool:
        if hint_index < 1:
            return False
        key = self._hint_key(user_ref, challenge_id)
        try:
            if hint_index == 1:
                self.table.put_item(
                    Item={**key, "unlocked": 1},
                    ConditionExpression=Attr("pk").not_exists(),
                )
            else:
                self.table.update_item(
                    Key=key,
                    UpdateExpression="SET unlocked = :next",
                    ConditionExpression=Attr("unlocked").eq(hint_index - 1),
                    ExpressionAttributeValues={":next": hint_index},
                )
            self.table.update_item(
                Key={"pk": self.CHALLENGES_PK, "sk": f"HINTCOUNTS#{challenge_id}"},
                UpdateExpression="ADD #unlocked :one",
                ExpressionAttributeNames={"#unlocked": "unlocked"},
                ExpressionAttributeValues={":one": 1},
            )
            return True
        except self.table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def hint_unlock_count(self, challenge_id: str) -> int:
        item = self.table.get_item(
            Key={"pk": self.CHALLENGES_PK, "sk": f"HINTCOUNTS#{challenge_id}"}, ConsistentRead=True,
        ).get("Item")
        return int(item.get("unlocked", 0)) if item else 0

    @staticmethod
    def _give_up_key(user_ref: str, challenge_id: str) -> dict[str, str]:
        return {"pk": f"GIVEUP#{challenge_id}", "sk": f"USER#{user_ref}"}

    def give_up(self, user_ref: str, challenge_id: str) -> None:
        self.table.put_item(Item={**self._give_up_key(user_ref, challenge_id),
                                  "timestamp_ms": int(time.time() * 1000)})

    def has_given_up(self, user_ref: str, challenge_id: str) -> bool:
        key = self._give_up_key(user_ref, challenge_id)
        return self.table.get_item(Key=key, ConsistentRead=True).get("Item") is not None

    def give_up_count(self, challenge_id: str) -> int:
        return len(self._query_all(f"GIVEUP#{challenge_id}"))

    @staticmethod
    def _writeup_pk(challenge_id: str) -> str:
        return f"WRITEUPS#{challenge_id}"

    def save_writeup(self, writeup: Writeup) -> None:
        self.table.put_item(Item={
            "pk": self._writeup_pk(writeup.challenge_id),
            "sk": f"WRITEUP#{writeup.writeup_id}",
            "writeup_id": writeup.writeup_id,
            "user_ref": writeup.user_ref,
            "challenge_id": writeup.challenge_id,
            "grade": writeup.grade,
            "wishes": writeup.wishes,
            "created_at": writeup.created_at,
            "has_solve": writeup.has_solve,
        })

    def attach_grade(self, challenge_id: str, writeup_id: str, grade: dict | Grade) -> None:
        """Persist structured grader output on the writeup index row."""
        grade_model = grade if isinstance(grade, Grade) else Grade.model_validate(grade)
        grade_data = grade_model.model_dump(mode="json")
        try:
            self.table.update_item(
                Key={"pk": self._writeup_pk(challenge_id), "sk": f"WRITEUP#{writeup_id}"},
                UpdateExpression="SET #grade = :grade",
                ExpressionAttributeNames={"#grade": "grade"},
                ExpressionAttributeValues={":grade": grade_data},
                ConditionExpression=Attr("writeup_id").exists(),
            )
        except self.table.meta.client.exceptions.ConditionalCheckFailedException as error:
            raise KeyError(writeup_id) from error
        self.table.put_item(Item={
            "pk": f"LEARNER#{grade_model.user}",
            "sk": f"GRADE#{challenge_id}#{writeup_id}",
            "grade": grade_data,
        })

    def learning_profile(self, user_ref: str) -> dict:
        grades = [
            Grade.model_validate(item["grade"])
            for item in self._query_all(f"LEARNER#{user_ref}", sort_prefix="GRADE#")
        ]
        usable = [grade for grade in grades if not grade.suspected_injection]
        criteria = ("root_cause", "exploitation", "impact", "mitigation", "clarity")
        return {
            "assessments": len(grades),
            "reviewed_assessments": len(usable),
            "rubric_avg": {
                criterion: round(sum(getattr(g.scores, criterion) for g in usable) / len(usable), 1)
                if usable else 0.0
                for criterion in criteria
            },
            "misconceptions": sorted({m for g in usable for m in g.misconceptions}),
            "solves": sum(g.solved for g in grades),
        }

    def writeups(self, challenge_id: str, user_ref: str | None = None) -> list[Writeup]:
        rows = self._query_all(self._writeup_pk(challenge_id), sort_prefix="WRITEUP#")
        return [Writeup(
            writeup_id=item["writeup_id"],
            user_ref=item["user_ref"],
            challenge_id=item["challenge_id"],
            text=None,
            # DynamoDB numbers deserialize as Decimal; round-trip through Grade (as learning_profile
            # does) so the template's `| tojson` gets plain JSON-safe types instead of raising.
            grade=Grade.model_validate(item["grade"]).model_dump(mode="json") if item.get("grade") else None,
            wishes=item.get("wishes", ""),
            created_at=int(item["created_at"]) if item.get("created_at") is not None else None,  # Decimal
            has_solve=bool(item.get("has_solve", False)),
        ) for item in rows if user_ref is None or item["user_ref"] == user_ref]

    def upsert_flag_counts(self, challenge_id: str, counts: dict[str, int]) -> None:
        """Store the worker's flag-generation summary for teacher reporting."""
        self.table.put_item(Item={
            "pk": self.CHALLENGES_PK,
            "sk": f"COUNTS#{challenge_id}",
            "challenge_id": challenge_id,
            "flags_generated": int(counts.get("flags_generated", 0)),
            "flag_actors": int(counts.get("flag_actors", 0)),
        })

    def flag_counts(self, challenge_id: str) -> dict[str, int]:
        item = self.table.get_item(
            Key={"pk": self.CHALLENGES_PK, "sk": f"COUNTS#{challenge_id}"}, ConsistentRead=True,
        ).get("Item")
        if item is None:
            return {"flags_generated": 0, "flag_actors": 0}
        return {"flags_generated": int(item.get("flags_generated", 0)),
                "flag_actors": int(item.get("flag_actors", 0))}
