"""Portal (PROJECT.md §5): challenge page, flag submission, writeups, feedback, teacher dashboard.

Local: `make portal` (sets FLAGLOOP_DEMO=1), then open /login/demo-alice (or demo-teacher).
"""

import io
import os
import json
import logging
import re
import secrets
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

from flagloop import config
from flagloop.adapter.handler import summary_key
from flagloop.flagsvc import flags, tokens
from flagloop.generator.handout import HANDOUT_EXCLUDE, LINE_HINT_INTRO, handout_problems
from flagloop.grader.demo import demo_meta, grade_demo_writeup
from flagloop.grader.handler import GradeJob
from flagloop.portal import history as student_history
from flagloop.portal import writeup as writeup_form
from flagloop.portal.outline import outline_for
from flagloop.portal.repo import DynamoRepo, MemoryRepo, Repo, User, Writeup
from flagloop.portal.views import portal_view
from flagloop.schemas import ControlJob, DailyReport, DeployJob
from flagloop.schemas.challenge import CHALLENGE_ID_PATTERN
from flagloop.storage import default_store

TEMPLATES = Jinja2Templates(env=Environment(loader=FileSystemLoader(Path(__file__).with_name("templates")),
                                            autoescape=True))
SESSION_COOKIE = "flagloop_session"
FLAG_ATTEMPTS_PER_MINUTE = 10
MAX_WRITEUP_CHARS = 20_000
MAX_SOLVE_BYTES = 100_000
LAUNCH_TOKEN_TTL_S = 12 * 3600
logger = logging.getLogger(__name__)
# task.html is generated from LLM text (escaped). Served with no scripts, no external loads, framed only by us.
TASK_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'self'; "
            "base-uri 'none'; form-action 'none'")


def task_key(challenge_id: str) -> str:
    return f"challenges/{challenge_id}/dist/task.html"


def handout_files(store, challenge_id: str) -> dict[str, str]:
    """dist/ code files for code.zip (the task sheet itself is not part of it)."""
    prefix = f"challenges/{challenge_id}/dist/"
    names = [key.removeprefix(prefix) for key in store.list(prefix)]
    return {name: store.read_text(prefix + name) for name in sorted(names)
            if "/" not in name and name not in HANDOUT_EXCLUDE}


def source_files(store, challenge_id: str) -> dict[str, str]:
    """The full source (src/ + Dockerfile) for the tutor; never offered to students."""
    prefix = f"challenges/{challenge_id}/"
    names = [key.removeprefix(prefix) for key in store.list(prefix + "src/") if "__pycache__" not in key]
    if store.exists(prefix + "Dockerfile"):
        names.append("Dockerfile")
    return {name: store.read_text(prefix + name) for name in sorted(names)}


def attachment(content: str | bytes, filename: str, media_type: str, headers: dict | None = None) -> Response:
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store", **(headers or {}),
    })


def zip_attachment(files: dict[str, str], folder: str, filename: str) -> Response:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(f"{folder}/{name}", text)
    return attachment(buffer.getvalue(), filename, "application/zip")


async def read_solve_upload(upload: UploadFile | None) -> tuple[str | None, str]:
    """(text, "") of an attached solve.py, (None, "") without one, (None, problem) if refused.

    The file is only stored and handed back as a download: it is never executed.
    """
    if upload is None or not upload.filename:
        return None, ""
    if not upload.filename.lower().endswith(".py"):
        return None, "Attach your solve script as a .py file."
    data = await upload.read(MAX_SOLVE_BYTES + 1)
    if len(data) > MAX_SOLVE_BYTES:
        return None, "Your solve.py is too large (max 100 KB)."
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "Your solve.py must be a UTF-8 text file."
    return (None, "Your solve.py must be a text file.") if "\x00" in text else (text, "")


def enqueue_grader(job: GradeJob) -> bool:
    """Queue one writeup for grading when a grader Lambda is configured."""
    function_name = os.environ.get("FLAGLOOP_GRADER_FUNCTION")
    if not function_name:
        return False
    import boto3

    client = boto3.client("lambda", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
    response = client.invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=job.model_dump_json().encode("utf-8"),
    )
    if response.get("StatusCode") != 202:
        raise RuntimeError("Grader Lambda did not accept the writeup job.")
    return True


# Tutor task controls and the worker action each one queues.
CONTROL_ACTIONS = {"stop": ("live", "stop"), "end": ("live", "stop"),
                   "restart": ("live", "restart"), "start": ("stopped", "start")}


def enqueue_job(job: DeployJob | ControlJob) -> bool:
    """Send a job (deploy after approval, or a tutor control) to the EC2 worker via the SQS queue."""
    queue_url = os.environ.get("FLAGLOOP_QUEUE_URL")
    if not queue_url:
        return False
    import boto3

    client = boto3.client("sqs", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
    client.send_message(QueueUrl=queue_url, MessageBody=job.model_dump_json())
    return True


def enqueue_deploy(job: DeployJob) -> bool:
    return enqueue_job(job)


def invoke_daily(report_challenge_id: str | None = None) -> bool:
    """Queue the daily run, or just the report for a named challenge."""
    function_name = os.environ.get("FLAGLOOP_DAILY_FUNCTION")
    if not function_name:
        return False
    import boto3

    client = boto3.client("lambda", region_name=os.environ.get("AWS_REGION", "eu-central-1"))
    payload = {"challenge_id": report_challenge_id, "report_only": True} if report_challenge_id else {}
    response = client.invoke(
        FunctionName=function_name,
        InvocationType="Event",
        Payload=json.dumps(payload).encode("utf-8"),
    )
    if response.get("StatusCode") != 202:
        raise RuntimeError("Daily adapter did not accept the job.")
    return True


def create_app(repo: Repo) -> FastAPI:
    app = FastAPI(title="flagloop portal")
    app.mount("/assets", StaticFiles(directory=Path(__file__).with_name("static")), name="assets")

    async def current_user(request: Request) -> User:
        user = repo.user_by_token(request.cookies.get(SESSION_COOKIE, ""))
        if user is None:
            raise HTTPException(401, "Open your personal login link first.")
        return user

    async def teacher(user: User = Depends(current_user)) -> User:
        if user.role != "teacher":
            raise HTTPException(403, "Teachers only.")
        return user

    def render(request: Request, name: str, **ctx) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request, name, {**ctx, "portal_view": portal_view(name, ctx)},
            headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
        )

    def challenge_page(request: Request, user: User, challenge_id: str, message: str = "", status: int = 200,
                       draft: str | None = None, writeup_saved: bool = False):
        chal = repo.challenge(challenge_id)
        if chal is None or chal.status != "live":
            raise HTTPException(404, "No such live challenge.")
        connection = urlsplit(chal.connection_info)
        if connection.scheme not in {"http", "https"} or not connection.netloc:
            raise HTTPException(500, "Challenge connection URL is invalid.")
        repo.record_participation(user.user_ref, chal.id)
        token = tokens.sign(config.secret("launch_secret"), user.user_ref, chal.id,
                            exp=int(time.time()) + LAUNCH_TOKEN_TTL_S)
        unlocked = repo.hints_unlocked(user.user_ref, chal.id)
        gave_up = repo.has_given_up(user.user_ref, chal.id)
        response = render(
            request, "challenge.html", user=user, chal=chal, message=message,
            launch_url=f"{chal.connection_info}/?flagloop_launch={token}",
            has_task=default_store().exists(task_key(chal.id)),
            solved=repo.has_solved(user.user_ref, chal.id), writeups=repo.writeups(chal.id, user.user_ref),
            hints_unlocked=unlocked,
            line_hint_waiting=bool(chal.hints) and unlocked < len(chal.hints)
            and chal.hints[-1].startswith(LINE_HINT_INTRO),
            # Only after a confirmed give-up: the outline is never in the page before.
            gave_up=gave_up, outline=outline_for(default_store(), chal.id) if gave_up else None,
            demo_feedback=os.environ.get("FLAGLOOP_DEMO") == "1",
            writeup_template=writeup_form.TEMPLATE, draft=draft, writeup_saved=writeup_saved,
        )
        response.status_code = status
        return response

    @app.get("/health")
    async def health() -> str:
        return "ok"

    @app.get("/login/{token}")
    async def login(token: str, request: Request) -> RedirectResponse:
        if repo.user_by_token(token) is None:
            raise HTTPException(401, "Unknown login link.")
        response = RedirectResponse("/", status_code=303)
        secure_cookie = bool(os.environ.get("AWS_LAMBDA_FUNCTION_NAME")) or request.url.scheme == "https"
        response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=secure_cookie)
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request, user: User = Depends(current_user)):
        return render(request, "index.html", user=user, challenges=repo.challenges("live"))

    @app.get("/profile", response_class=HTMLResponse)
    async def learning_profile(request: Request, user: User = Depends(current_user)):
        return render(request, "profile.html", user=user, profile=repo.learning_profile(user.user_ref),
                      history=student_history.history(repo, user.user_ref))

    @app.get("/c/{challenge_id}", response_class=HTMLResponse)
    async def show_challenge(request: Request, challenge_id: str, user: User = Depends(current_user)):
        return challenge_page(request, user, challenge_id)

    def live_challenge(challenge_id: str):
        chal = repo.challenge(challenge_id)
        if chal is None or chal.status != "live":
            raise HTTPException(404, "No such live challenge.")
        return chal

    @app.get("/c/{challenge_id}/task", response_class=HTMLResponse)
    async def task_sheet(challenge_id: str, user: User = Depends(current_user)):
        live_challenge(challenge_id)
        store = default_store()
        if not store.exists(task_key(challenge_id)):
            raise HTTPException(404, "No task sheet for this challenge.")
        return HTMLResponse(store.read_text(task_key(challenge_id)),
                            headers={"Content-Security-Policy": TASK_CSP, "X-Content-Type-Options": "nosniff"})

    def handout_zip(challenge_id: str) -> Response:
        store = default_store()
        files = handout_files(store, challenge_id)
        # Only sanitized handouts (they come with a task sheet). Older dist/ dirs hold the raw app incl. flag handling.
        if not files or not store.exists(task_key(challenge_id)) or handout_problems(files):
            raise HTTPException(404, "No code handout for this challenge.")
        return zip_attachment(files, challenge_id, f"{challenge_id}-code.zip")

    @app.get("/c/{challenge_id}/code.zip")
    async def code_zip(challenge_id: str, user: User = Depends(current_user)):
        live_challenge(challenge_id)
        return handout_zip(challenge_id)

    # --- history downloads: only challenges this student handed something in for ---------------

    def own_entry(user: User, challenge_id: str) -> tuple:
        chal = repo.challenge(challenge_id) if re.fullmatch(CHALLENGE_ID_PATTERN, challenge_id) else None
        entry = student_history.entry(repo, user.user_ref, chal) if chal else None
        if entry is None:
            raise HTTPException(404, "Nothing in your history for this challenge.")
        return chal, entry

    def own_writeup(user: User, challenge_id: str, writeup_id: str) -> Writeup:
        own_entry(user, challenge_id)
        for item in repo.writeups(challenge_id, user.user_ref):
            if item.writeup_id == writeup_id:
                return item
        raise HTTPException(404, "No such writeup of yours.")

    def stored(key: str, filename: str, media_type: str) -> Response:
        store = default_store()
        if not store.exists(key):
            raise HTTPException(404, "That file is not available.")
        return attachment(store.read_text(key), filename, media_type)

    @app.get("/history/{challenge_id}/code.zip")
    async def history_code(challenge_id: str, user: User = Depends(current_user)):
        own_entry(user, challenge_id)
        return handout_zip(challenge_id)

    @app.get("/history/{challenge_id}/task")
    async def history_task(challenge_id: str, user: User = Depends(current_user)):
        chal, _ = own_entry(user, challenge_id)
        store = default_store()
        if store.exists(task_key(challenge_id)):
            return attachment(store.read_text(task_key(challenge_id)), f"{challenge_id}-task.html",
                              "text/html; charset=utf-8", {"Content-Security-Policy": TASK_CSP})
        return attachment(chal.description, f"{challenge_id}-task.txt", "text/plain; charset=utf-8")

    @app.get("/history/{challenge_id}/solve.py")
    async def history_reference_solve(challenge_id: str, user: User = Depends(current_user)):
        _, entry = own_entry(user, challenge_id)
        if not entry["finished"]:  # it would solve a running challenge
            raise HTTPException(403, "The reference solution is available once the challenge has ended.")
        return stored(f"challenges/{challenge_id}/solve.py", f"{challenge_id}-solve.py",
                      "text/x-python; charset=utf-8")

    @app.get("/history/{challenge_id}/stats.json")
    async def history_stats(challenge_id: str, user: User = Depends(current_user)):
        _, entry = own_entry(user, challenge_id)
        data = {"challenge_id": challenge_id, "gave_up": entry["gave_up"], **entry["stats"],
                "assessments": [{"writeup_id": w["id"], "date": w["date"],
                                 "scores": (w["grade"] or {}).get("scores")} for w in entry["writeups"]]}
        return attachment(json.dumps(data, indent=2), f"{challenge_id}-stats.json", "application/json")

    @app.get("/history/{challenge_id}/writeups/{writeup_id}.md")
    async def history_writeup(challenge_id: str, writeup_id: str, user: User = Depends(current_user)):
        item = own_writeup(user, challenge_id, writeup_id)
        store = default_store()
        key = f"writeups/{challenge_id}/{item.writeup_id}.md"
        if not store.exists(key):
            raise HTTPException(404, "That file is not available.")
        return attachment(writeup_form.join(store.read_text(key), item.wishes),
                          f"{challenge_id}-{item.writeup_id}.md", "text/markdown; charset=utf-8")

    @app.get("/history/{challenge_id}/writeups/{writeup_id}/solve.py")
    async def history_own_solve(challenge_id: str, writeup_id: str, user: User = Depends(current_user)):
        item = own_writeup(user, challenge_id, writeup_id)
        return stored(f"solutions/{challenge_id}/{item.writeup_id}.py", f"{challenge_id}-my-solve.py",
                      "text/plain; charset=utf-8")

    @app.post("/c/{challenge_id}/flag", response_class=HTMLResponse)
    async def submit_flag(request: Request, challenge_id: str, flag: str = Form(max_length=100),
                    user: User = Depends(current_user)):
        chal = repo.challenge(challenge_id)
        if chal is None or chal.status != "live":
            raise HTTPException(404, "No such live challenge.")
        if not repo.reserve_flag_attempt(user.user_ref, challenge_id, FLAG_ATTEMPTS_PER_MINUTE, 60):
            return challenge_page(request, user, challenge_id, "Too many attempts, wait a minute.", status=429)
        result = flags.check_submission(config.secret("flag_secret"), challenge_id, flag, user.user_ref)
        repo.record_submission(user.user_ref, challenge_id, result)
        message = {
            "solved": "Correct flag. Now write up how you did it.",
            "foreign": "This flag was generated for someone else. Get your own.",
            "invalid": "Wrong flag.",
        }[result]
        return challenge_page(request, user, challenge_id, message)

    @app.post("/c/{challenge_id}/hints/{hint_index}", response_class=HTMLResponse)
    async def unlock_hint(request: Request, challenge_id: str, hint_index: int, user: User = Depends(current_user)):
        chal = repo.challenge(challenge_id)
        if chal is None or chal.status != "live":
            raise HTTPException(404, "No such live challenge.")
        if hint_index > len(chal.hints) or not repo.unlock_hint(user.user_ref, challenge_id, hint_index):
            return challenge_page(request, user, challenge_id, "Unlock hints in order.", status=409)
        return challenge_page(request, user, challenge_id, f"Hint {hint_index} unlocked.")

    @app.post("/c/{challenge_id}/give-up", response_class=HTMLResponse)
    async def give_up(request: Request, challenge_id: str, confirm: str = Form("", max_length=3),
                      user: User = Depends(current_user)):
        live_challenge(challenge_id)
        if repo.has_solved(user.user_ref, challenge_id):
            return challenge_page(request, user, challenge_id, "You already solved this one.", status=409)
        if confirm != "yes":
            return challenge_page(request, user, challenge_id, "Confirm that you want to give up.", status=400)
        repo.give_up(user.user_ref, challenge_id)
        return challenge_page(request, user, challenge_id,
                              "Here is the outline. You can still submit the flag and your writeup.")

    @app.post("/c/{challenge_id}/writeup", response_class=HTMLResponse)
    async def submit_writeup(request: Request, challenge_id: str, text: str = Form(max_length=MAX_WRITEUP_CHARS),
                             solve: UploadFile | None = File(None), user: User = Depends(current_user)):
        chal = repo.challenge(challenge_id)
        if chal is None or chal.status != "live":
            raise HTTPException(404, "No such live challenge.")
        graded, wishes = writeup_form.split(text)
        if not writeup_form.has_content(graded):
            return challenge_page(request, user, challenge_id, "Fill in the template before you submit.",
                                  status=422, draft=text)
        solve_text, problem = await read_solve_upload(solve)
        if problem:
            return challenge_page(request, user, challenge_id, problem, status=422, draft=text)
        writeup = Writeup(f"w_{secrets.token_hex(6)}", user.user_ref, challenge_id, graded, wishes=wishes,
                          created_at=int(time.time()), has_solve=solve_text is not None)
        store = default_store()
        if solve_text is not None:
            store.write_text(f"solutions/{challenge_id}/{writeup.writeup_id}.py", solve_text)
        # Only the graded part is stored for the grader; the wishes go to the tutor dashboard.
        store.write_text(f"writeups/{challenge_id}/{writeup.writeup_id}.md", graded)
        repo.save_writeup(writeup)
        job = GradeJob(
            writeup_id=writeup.writeup_id,
            challenge_id=challenge_id,
            user=user.user_ref,
            solved=repo.has_solved(user.user_ref, challenge_id),
            foreign_flag=repo.has_foreign_flag(user.user_ref, challenge_id),
        )
        if os.environ.get("FLAGLOOP_DEMO") == "1":
            meta_key = f"challenges/{challenge_id}/meta.json"
            if not store.exists(meta_key):
                store.write_text(meta_key, demo_meta(challenge_id).model_dump_json(indent=2))
            grade = grade_demo_writeup(
                writeup_id=job.writeup_id,
                user=job.user,
                challenge_id=job.challenge_id,
                solved=job.solved,
                foreign_flag=job.foreign_flag,
                text=graded,
            )
            repo.attach_grade(challenge_id, writeup.writeup_id, grade)
            store.write_text(f"grades/{challenge_id}/{writeup.writeup_id}.json", grade.model_dump_json(indent=2))
            message = "Demo feedback is ready (simulated rubric; AWS uses Bedrock)."
        elif enqueue_grader(job):
            message = "Writeup received. Feedback follows after grading."
        else:
            message = "Writeup received. Grading is not configured in this environment."
        return challenge_page(request, user, challenge_id, message, writeup_saved=True)

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard(request: Request, user: User = Depends(teacher)):
        rows = []
        store = default_store()
        for chal in repo.challenges():
            ws = repo.writeups(chal.id)
            stats = repo.challenge_stats(chal.id)
            graded = [w.grade for w in ws if w.grade and not w.grade.get("suspected_injection", False)]
            scores = [g["scores"] for g in graded]
            criteria = ("root_cause", "exploitation", "impact", "mitigation", "clarity")
            rubric_avg = {
                criterion: round(sum(float(s[criterion]) for s in scores) / len(scores), 1) if scores else 0.0
                for criterion in criteria
            }
            misconceptions = {}
            for grade in graded:
                for misconception in grade.get("misconceptions", []):
                    misconceptions[misconception] = misconceptions.get(misconception, 0) + 1
            rows.append({
                "chal": chal,
                **repo.flag_counts(chal.id),
                **stats,
                "writeups": len(ws),
                "wishes": [w.wishes for w in sorted(ws, key=lambda w: w.created_at or 0) if w.wishes][-20:],
                "gave_up": repo.give_up_count(chal.id),
                "hints_unlocked": repo.hint_unlock_count(chal.id),
                "writeups_with_flag": sum(repo.has_solved(w.user_ref, chal.id) for w in ws),
                "writeups_with_correct_mitigation": sum(g["mitigation_correct"] for g in graded),
                "suspected_injections": sum(bool(w.grade and w.grade.get("suspected_injection")) for w in ws),
                "rubric_avg": rubric_avg,
                "misconceptions": [name for name, _ in sorted(misconceptions.items(), key=lambda row: (-row[1], row[0]))[:3]],
                "report": DailyReport.model_validate_json(store.read_text(f"reports/{chal.id}.json"))
                if store.exists(f"reports/{chal.id}.json") else None,
                "teacher_summary": json.loads(store.read_text(summary_key(chal.id)))["summary"]
                if store.exists(summary_key(chal.id)) else None,
            })
        return render(request, "dashboard.html", user=user, rows=rows,
                      message=request.query_params.get("message", ""),
                      demo_feedback=os.environ.get("FLAGLOOP_DEMO") == "1")

    def known_challenge(challenge_id: str):
        """Any status: the tutor also reads drafts and finished challenges."""
        chal = repo.challenge(challenge_id) if re.fullmatch(CHALLENGE_ID_PATTERN, challenge_id) else None
        if chal is None:
            raise HTTPException(404, "No such challenge.")
        return chal

    @app.get("/dashboard/challenges/{challenge_id}/code.zip")
    async def tutor_code(challenge_id: str, user: User = Depends(teacher)):
        known_challenge(challenge_id)
        files = source_files(default_store(), challenge_id)
        if not files:
            raise HTTPException(404, "No source files for this challenge.")
        return zip_attachment(files, challenge_id, f"{challenge_id}-source.zip")

    @app.get("/dashboard/challenges/{challenge_id}/solve.py")
    async def tutor_solve(challenge_id: str, user: User = Depends(teacher)):
        known_challenge(challenge_id)
        store = default_store()
        key = f"challenges/{challenge_id}/solve.py"
        if not store.exists(key):
            raise HTTPException(404, "No reference solution for this challenge.")
        return attachment(store.read_text(key), f"{challenge_id}-solve.py", "text/x-python; charset=utf-8")

    @app.get("/dashboard/challenges/{challenge_id}/task")
    async def tutor_task(challenge_id: str, user: User = Depends(teacher)):
        chal = known_challenge(challenge_id)
        store = default_store()
        if store.exists(task_key(challenge_id)):
            return attachment(store.read_text(task_key(challenge_id)), f"{challenge_id}-task.html",
                              "text/html; charset=utf-8", {"Content-Security-Policy": TASK_CSP})
        return attachment(chal.description, f"{challenge_id}-task.txt", "text/plain; charset=utf-8")

    @app.post("/dashboard/approve/{challenge_id}")
    async def approve(challenge_id: str, user: User = Depends(teacher)) -> RedirectResponse:
        if not repo.transition_deployment(challenge_id, expected_status="awaiting_approval",
                                          expected_approved=False, status="awaiting_approval", approved=True):
            raise HTTPException(409, "Challenge is not awaiting approval.")
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/dashboard/start/{challenge_id}")
    async def start_deployment(challenge_id: str, user: User = Depends(teacher)) -> RedirectResponse:
        if not repo.transition_deployment(challenge_id, expected_status="awaiting_approval",
                                          expected_approved=True, status="deploying", approved=False):
            raise HTTPException(409, "Challenge is not ready to deploy.")
        try:
            queued = enqueue_deploy(DeployJob(challenge_id=challenge_id))
        except ClientError as error:
            # A server-side failure can leave delivery uncertain. Keep the claim in that case.
            if error.response["ResponseMetadata"]["HTTPStatusCode"] >= 500:
                raise
            queued = False
            message = "The+deployment+queue+rejected+the+request.+You+can+retry."
        else:
            message = "Deployment+queue+is+not+configured."
        if not queued:
            repo.transition_deployment(challenge_id, expected_status="deploying", expected_approved=False,
                                       status="awaiting_approval", approved=True)
            return RedirectResponse(f"/dashboard?message={message}", status_code=303)
        return RedirectResponse("/dashboard?message=Deployment+started.+Refresh+to+check+progress.", status_code=303)

    @app.post("/dashboard/control/{challenge_id}/{action}")
    async def control(challenge_id: str, action: str, user: User = Depends(teacher)) -> RedirectResponse:
        """Start / stop / restart a deployed challenge (container + route) via the worker."""
        if action not in CONTROL_ACTIONS:
            raise HTTPException(404, "Unknown action.")
        allowed_from, worker_action = CONTROL_ACTIONS[action]
        challenge = repo.challenge(challenge_id)
        if challenge is None or challenge.status != allowed_from:
            raise HTTPException(409, f"Only a {allowed_from} challenge can be {action}ed.")
        if (action in {"start", "restart"} and challenge.deadline_at is not None
                and challenge.deadline_at <= time.time()):
            raise HTTPException(409, "A finished challenge cannot be started or rebooted.")
        if not repo.transition_deployment(challenge_id, expected_status=allowed_from,
                                          expected_approved=False, status="deploying", approved=False):
            raise HTTPException(409, "This challenge already has a pending action.")
        if action == "end":
            repo.set_end_time(challenge_id, int(time.time()))
        try:
            queued = enqueue_job(ControlJob(challenge_id=challenge_id, action=worker_action))
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 500) >= 500:
                raise
            queued = False
            message = "The+job+queue+rejected+the+request.+You+can+retry."
        else:
            message = "Job+queue+is+not+configured."
        if not queued:
            if action == "end":
                repo.set_end_time(challenge_id, None)
            repo.transition_deployment(challenge_id, expected_status="deploying", expected_approved=False,
                                       status=allowed_from, approved=False)
            return RedirectResponse(f"/dashboard?message={message}", status_code=303)
        if action == "end":
            try:
                report_queued = invoke_daily(report_challenge_id=challenge_id)
            except (BotoCoreError, ClientError, RuntimeError) as error:
                logger.warning("Could not queue report for %s (%s)", challenge_id, type(error).__name__)
                report_queued = False
            message = ("Shutdown+and+daily+report+queued." if report_queued
                       else "Shutdown+queued.+The+daily+report+could+not+be+queued.")
            return RedirectResponse(f"/dashboard?message={message}", status_code=303)
        verb = {"stop": "Stopping", "restart": "Rebooting", "start": "Starting"}[action]
        return RedirectResponse(f"/dashboard?message={verb}+{challenge_id}.+Reload+in+a+few+seconds.", status_code=303)

    @app.post("/dashboard/fast-forward")
    async def fast_forward(user: User = Depends(teacher)) -> RedirectResponse:
        live = repo.challenges("live")
        if not live:
            return RedirectResponse("/dashboard?message=No+live+challenge+to+report.", status_code=303)
        if not invoke_daily():
            return RedirectResponse("/dashboard?message=Daily+adapter+is+not+configured.", status_code=303)
        # Drafts are shown only after Docker validation passed; failed ones stay in the logs.
        return RedirectResponse("/dashboard?message=Daily+run+started.+The+new+challenge+appears+here+for+approval"
                                "+once+it+has+passed+validation+(a+few+minutes).", status_code=303)

    return app


def build_app() -> FastAPI:
    """App factory (uvicorn --factory, Lambda handler). Fails closed: demo users only locally and on request."""
    if os.environ.get("FLAGLOOP_DEMO") == "1":
        if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
            raise RuntimeError("demo users are never allowed in AWS")
        return create_app(MemoryRepo.demo())
    if not os.environ.get("FLAGLOOP_TABLE"):
        raise RuntimeError("FLAGLOOP_TABLE is required outside local demo mode")
    return create_app(DynamoRepo.from_env())
