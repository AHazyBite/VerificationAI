"""Command line.

  python -m app.cli migrate            apply migrations (owner role)
  python -m app.cli seed               load the synthetic practice, users and schedule
  python -m app.cli run-nightly        run the nightly primary job now (appointments 7-10 days out)
  python -m app.cli run-refresh        run the refresh job now (tomorrow's appointments)
  python -m app.cli run-today          verify today's appointments now (same-day / new patients)
  python -m app.cli run-rollover       queue the January benefit-year re-verification
  python -m app.cli purge              apply the retention policy now
  python -m app.cli worker             job worker + scheduler loop
  python -m app.cli create-user EMAIL NAME ROLE
  python -m app.cli totp EMAIL         print the current MFA code (development only)
  python -m app.cli verify-audit       check the audit log hash chain
"""
from __future__ import annotations

import argparse
import getpass
import logging
import sys
import time
from datetime import timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal, get_owner_engine
from app.core.logging import configure_logging, log_event
from app.core.timeutil import today_local

logger = logging.getLogger("cli")

DEV_PASSWORD = "Synthetic-Demo-2026!"
DEV_TOTP_SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
DEV_USERS = [
    ("admin@leesburg.test", "Avery Admin", "admin"),
    ("coordinator@leesburg.test", "Casey Coordinator", "coordinator"),
    ("frontdesk@leesburg.test", "Frankie Frontdesk", "front_desk"),
]


def cmd_migrate(args) -> int:
    from alembic import command
    from alembic.config import Config
    from pathlib import Path

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    command.upgrade(cfg, "head")
    return 0


def cmd_seed(args) -> int:
    """Synthetic data only. Refuses to run in production."""
    from sqlalchemy.orm import Session

    from app import seed_data as sd
    from app.adapters.pms.mock import MockPMS
    from app.core.security import hash_password
    from app.models import Practice, User
    from app.services import sync

    settings = get_settings()
    if settings.app_env == "production":
        print("seed is disabled in production", file=sys.stderr)
        return 2
    with Session(get_owner_engine()) as db:
        practice = db.scalars(select(Practice)).first()
        if practice is None:
            practice = Practice(name=sd.PRACTICE_NAME, npi=settings.provider_npi, settings={})
            db.add(practice)
            db.flush()
        for email, name, role in DEV_USERS:
            if db.scalars(select(User).where(User.email == email)).first() is None:
                db.add(User(practice_id=practice.id, email=email, display_name=name, role=role,
                            password_hash=hash_password(DEV_PASSWORD),
                            totp_secret=DEV_TOTP_SECRET, totp_confirmed=True))
        pms = MockPMS()
        today = today_local()
        sync.sync_all_patients(db, practice.id, pms)
        sync.sync_schedule(db, practice.id, pms, today, today + timedelta(days=30))
        claims = sync.sync_claims(db, practice.id, pms, today - timedelta(days=400), today)
        db.commit()
        log_event(logger, "seed_complete", patients=len(sd.PATIENTS), claims=claims)
    print("Seeded synthetic practice. Demo users: see DEMO.md")
    return 0


def _run_window(kind: str, start_offset: int, end_offset: int) -> int:
    from app.adapters.factory import get_eligibility_sources, get_pms
    from app.models import VerificationRun
    from app.services.verification import execute_run
    from app.worker.jobs import queue_runs_for_window

    settings = get_settings()
    today = today_local()
    with SessionLocal() as db:
        run_ids = queue_runs_for_window(db, settings, today + timedelta(days=start_offset),
                                        today + timedelta(days=end_offset), kind, inline=True)
        pms, sources = get_pms(settings), get_eligibility_sources(settings)
        tally: dict[str, int] = {}
        for run_id in run_ids:
            run = db.get(VerificationRun, run_id)
            status = execute_run(db, run, pms, sources, settings)
            db.commit()
            tally[status] = tally.get(status, 0) + 1
    print(f"{kind}: {len(run_ids)} run(s)", " ".join(f"{k}={v}" for k, v in sorted(tally.items())))
    return 0


def cmd_run_nightly(args) -> int:
    s = get_settings()
    return _run_window("primary", s.primary_days_min, s.primary_days_max)


def cmd_run_refresh(args) -> int:
    return _run_window("refresh", 1, 1)


def cmd_run_today(args) -> int:
    return _run_window("on_demand", 0, 0)


def cmd_run_rollover(args) -> int:
    from app.worker.jobs import enqueue

    with SessionLocal() as db:
        enqueue(db, "rollover", dedupe_key=f"rollover:{today_local().year}")
        db.commit()
    print("rollover queued; the worker will schedule January re-verification per plan")
    return 0


def cmd_purge(args) -> int:
    from app.models import Job
    from app.worker.jobs import handle_purge

    with SessionLocal() as db:
        handle_purge(db, Job(kind="purge_retention", payload={}), get_settings())
    return 0


def cmd_worker(args) -> int:
    from app.worker.jobs import claim_next, recover_stale, run_job, schedule_due_jobs

    settings = get_settings()
    settings.assert_safe_to_start()
    log_event(logger, "worker_started")
    last_schedule = 0.0
    while True:
        with SessionLocal() as db:
            if time.monotonic() - last_schedule > 60:
                recover_stale(db)
                schedule_due_jobs(db, settings)
                last_schedule = time.monotonic()
            job = claim_next(db)
            if job is not None:
                run_job(db, job, settings)
                continue
        if args.once:
            return 0
        time.sleep(5)


def cmd_create_user(args) -> int:
    from sqlalchemy.orm import Session

    from app.core.security import hash_password, validate_password
    from app.models import Practice, User

    if args.role not in ("admin", "coordinator", "front_desk"):
        print("role must be admin, coordinator or front_desk", file=sys.stderr)
        return 2
    password = getpass.getpass("Password: ")
    problem = validate_password(password)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    with Session(get_owner_engine()) as db:
        practice = db.scalars(select(Practice)).first()
        if practice is None:
            practice = Practice(name=get_settings().provider_name, settings={})
            db.add(practice)
            db.flush()
        db.add(User(practice_id=practice.id, email=args.email.lower(), display_name=args.name,
                    role=args.role, password_hash=hash_password(password)))
        db.commit()
    print("User created. They will enroll an authenticator app at first sign-in.")
    return 0


def cmd_totp(args) -> int:
    import pyotp
    from sqlalchemy.orm import Session

    from app.models import User

    if get_settings().app_env == "production":
        print("disabled in production", file=sys.stderr)
        return 2
    with Session(get_owner_engine()) as db:
        user = db.scalars(select(User).where(User.email == args.email.lower())).first()
        if user is None or not user.totp_secret:
            print("no such user or MFA not enrolled", file=sys.stderr)
            return 1
        print(pyotp.TOTP(user.totp_secret).now())
    return 0


def cmd_verify_audit(args) -> int:
    from app.core.audit import verify_chain

    with SessionLocal() as db:
        ok, bad_id = verify_chain(db)
    print("audit chain OK" if ok else f"audit chain BROKEN at row {bad_id}")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    configure_logging(get_settings().log_level)
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn in [("migrate", cmd_migrate), ("seed", cmd_seed), ("run-nightly", cmd_run_nightly),
                     ("run-refresh", cmd_run_refresh), ("run-today", cmd_run_today),
                     ("run-rollover", cmd_run_rollover), ("purge", cmd_purge), ("verify-audit", cmd_verify_audit)]:
        sub.add_parser(name).set_defaults(fn=fn)
    worker = sub.add_parser("worker")
    worker.add_argument("--once", action="store_true", help="drain due jobs and exit")
    worker.set_defaults(fn=cmd_worker)
    create = sub.add_parser("create-user")
    create.add_argument("email")
    create.add_argument("name")
    create.add_argument("role")
    create.set_defaults(fn=cmd_create_user)
    totp = sub.add_parser("totp")
    totp.add_argument("email")
    totp.set_defaults(fn=cmd_totp)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
