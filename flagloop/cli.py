"""Local entry point (`uv run flagloop …`). Same functions as the Lambdas and the worker."""

import argparse
from datetime import date
from pathlib import Path


def cmd_generate(args: argparse.Namespace) -> None:
    from flagloop.adapter.rules import recommend
    from flagloop.generator.generate import generate
    from flagloop.storage import default_store

    rec = recommend(args.category, history=[])
    cid = generate(default_store(), args.category, rec, rationale="Local run.", day=1, today=date.today())
    print(cid)


def cmd_materialize(args: argparse.Namespace) -> None:
    from flagloop.generator.generate import materialize_from_template
    from flagloop.storage import default_store

    cid = materialize_from_template(
        default_store(), args.template, today=date.today(), challenge_domain=args.domain
    )
    print(cid)


def cmd_validate(args: argparse.Namespace) -> None:
    from flagloop.validator.validate import validate

    print(validate(Path(args.dir), attempt=1).model_dump_json(indent=2))


def cmd_deploy(args: argparse.Namespace) -> None:
    from flagloop.deployer.deploy import deploy

    deploy(Path(args.dir))


def cmd_grade(args: argparse.Namespace) -> None:
    from flagloop.adapter.rules import recommend
    from flagloop.grader.report import FlagCounts, PortalStats, build_report
    from flagloop.schemas import Grade, Meta
    from flagloop.storage import default_store

    requested_date = date.fromisoformat(args.date)
    store = default_store()
    grades_by_challenge: dict[str, list[Grade]] = {}
    for key in store.list("grades/"):
        grade = Grade.model_validate_json(store.read_text(key))
        grades_by_challenge.setdefault(grade.challenge_id, []).append(grade)

    written = 0
    for challenge_id, grades in sorted(grades_by_challenge.items()):
        meta = Meta.model_validate_json(store.read_text(f"challenges/{challenge_id}/meta.json"))
        if meta.date != requested_date:
            continue
        students = {grade.user for grade in grades}
        report = build_report(
            challenge_id,
            requested_date,
            grades,
            PortalStats(
                participants=len(students),
                solves=len({grade.user for grade in grades if grade.solved}),
                foreign_flags=sum(grade.foreign_flag for grade in grades),
            ),
            FlagCounts(),
        )
        recommendation = recommend(meta.category, [(meta.vuln_class, report)])
        report = report.model_copy(update={"recommendation": recommendation})
        key = f"reports/{challenge_id}.json"
        store.write_text(key, report.model_dump_json(indent=2))
        print(key)
        written += 1
    if not written:
        print(f"No graded writeups found for {requested_date.isoformat()}.")


def cmd_day(args: argparse.Namespace) -> None:
    """Local daily loop (PROJECT.md §5.1): adapter → generate → validate → (approval) → deploy.

    Deploy is opt-in (--deploy) and off by default; the real deploy runs on the EC2 worker.
    """
    from flagloop.adapter.rules import recommend
    from flagloop.generator.generate import generate
    from flagloop.storage import default_store
    from flagloop.validator.validate import validate
    from flagloop.worker import materialize

    store = default_store()
    rec = recommend(args.category, history=[])
    rationale = rec.notes or f"Daily {args.category} challenge ({rec.vuln_class})."
    print(f"adapter: class={rec.vuln_class} mode={rec.next_mode} delta={rec.difficulty_delta}")

    cid = generate(store, args.category, rec, rationale=rationale, day=1, today=date.today(),
                   challenge_domain=args.domain)
    print(f"generated: {cid}")

    local = materialize(store, cid)
    result = validate(local, attempt=1)
    status = "awaiting_approval" if result.passed else "failed"
    print(f"validated: passed={result.passed} → status={status}")
    if not result.passed:
        for name, check in result.checks.items():
            if not check.passed:
                print(f"  {name}: {check.detail[:120]}")
        return

    if args.deploy:
        from flagloop.deployer.deploy import deploy

        deploy(local)
        print(f"deployed: http://{cid}.{args.domain}")
    else:
        print("approval step: re-run with --deploy to deploy (deploy normally runs on the EC2 worker).")


def cmd_up(args: argparse.Namespace) -> None:
    from flagloop.deployer.deploy import ensure_flagsvc

    ensure_flagsvc()
    print("flagsvc running. Caddy: run `caddy run --config infra/ec2/Caddyfile` if you need routing.")


def cmd_down(args: argparse.Namespace) -> None:
    from flagloop.validator.docker_run import stop

    stop("flagsvc")


def cmd_flagsvc(args: argparse.Namespace) -> None:
    from flagloop.flagsvc.server import main

    main()


def cmd_worker(args: argparse.Namespace) -> None:
    from flagloop.worker import main

    main()


def main() -> None:
    parser = argparse.ArgumentParser(prog="flagloop")
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("generate", help="generate one challenge")
    p.add_argument("--category", default="web", choices=["web", "crypto"])
    p.set_defaults(func=cmd_generate)
    p = sub.add_parser("materialize", help="write a challenge dir from a template's fallback (no LLM)")
    p.add_argument("--template", required=True)
    p.add_argument("--domain", default="localhost")
    p.set_defaults(func=cmd_materialize)
    p = sub.add_parser("validate", help="validate a challenge dir (needs Docker)")
    p.add_argument("dir")
    p.set_defaults(func=cmd_validate)
    p = sub.add_parser("deploy", help="deploy a challenge dir (needs Docker)")
    p.add_argument("dir")
    p.set_defaults(func=cmd_deploy)
    p = sub.add_parser("grade", help="grade writeups + daily report")
    p.add_argument("--date", required=True)
    p.set_defaults(func=cmd_grade)
    p = sub.add_parser("day", help="daily loop locally: adapter → generate → validate → (--deploy)")
    p.add_argument("--category", default="web", choices=["web", "crypto"])
    p.add_argument("--domain", default="localhost")
    p.add_argument("--deploy", action="store_true", help="also deploy if validation passes (opt-in)")
    p.set_defaults(func=cmd_day)
    for name, func, help_ in [
        ("up", cmd_up, "start flagsvc (Docker)"),
        ("down", cmd_down, "stop flagsvc"),
        ("flagsvc", cmd_flagsvc, "run flagsvc in the foreground (no Docker)"),
        ("worker", cmd_worker, "run the SQS worker (EC2)"),
    ]:
        sub.add_parser(name, help=help_).set_defaults(func=func)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
