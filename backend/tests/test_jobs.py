"""Postgres job queue: SKIP LOCKED claiming, retries, scheduler, retention."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, text

from app.core.db import SessionLocal, get_owner_engine
from app.models import Job, RawResponse, UploadedDocument, VerificationRun
from app.worker import jobs


def test_two_workers_never_claim_the_same_job(db):
    jobs.enqueue(db, "noop_a")
    jobs.enqueue(db, "noop_b")
    db.commit()
    with SessionLocal() as w1, SessionLocal() as w2:
        # Worker 1 holds a row lock inside an open transaction; worker 2 must skip it.
        first = w1.scalars(select(Job).where(Job.status == "queued").order_by(Job.run_at, Job.id)
                           .limit(1).with_for_update(skip_locked=True)).first()
        second = w2.scalars(select(Job).where(Job.status == "queued").order_by(Job.run_at, Job.id)
                            .limit(1).with_for_update(skip_locked=True)).first()
        assert first.id != second.id
        w1.rollback(); w2.rollback()
    a, b = jobs.claim_next(db), jobs.claim_next(db)
    assert {a.kind, b.kind} == {"noop_a", "noop_b"} and jobs.claim_next(db) is None
    assert a.status == "running" and a.attempts == 1


def test_future_jobs_wait(db):
    jobs.enqueue(db, "later", run_at=datetime.now(timezone.utc) + timedelta(hours=1))
    db.commit()
    assert jobs.claim_next(db) is None


def test_dedupe_key(db):
    assert jobs.enqueue(db, "nightly_primary", dedupe_key="nightly_primary:2026-12-09") is not None
    assert jobs.enqueue(db, "nightly_primary", dedupe_key="nightly_primary:2026-12-09") is None
    db.commit()
    assert len(db.scalars(select(Job)).all()) == 1


def test_scheduler_queues_nightly_jobs_once_and_rollover_in_december(db):
    from app.core.config import get_settings

    tz = ZoneInfo("America/New_York")
    jobs.schedule_due_jobs(db, get_settings(), now_local=datetime(2026, 12, 9, 0, 30, tzinfo=tz))
    assert db.scalars(select(Job)).all() == []                           # before the nightly hour
    for _ in range(3):
        jobs.schedule_due_jobs(db, get_settings(), now_local=datetime(2026, 12, 9, 1, 5, tzinfo=tz))
    kinds = sorted(j.kind for j in db.scalars(select(Job)))
    assert kinds == ["nightly_primary", "nightly_refresh", "purge_retention", "rollover"]
    jobs.schedule_due_jobs(db, get_settings(), now_local=datetime(2027, 3, 9, 1, 5, tzinfo=tz))
    assert sorted(j.kind for j in db.scalars(select(Job))).count("rollover") == 1      # only in December


def test_worker_runs_the_nightly_job_end_to_end(seeded):
    db = seeded
    jobs.enqueue(db, "nightly_primary")
    db.commit()
    ran = jobs.drain(db)
    db.expire_all()
    runs = db.scalars(select(VerificationRun)).all()
    assert len(runs) == 24 and ran >= 25
    # The timeout patient was sent back for a retry with backoff, not failed.
    waiting = db.scalars(select(Job).where(Job.status == "queued")).all()
    assert len(waiting) == 2 and all(j.kind == "verify_run" and j.run_at > datetime.now(timezone.utc) for j in waiting)
    assert {r.status for r in runs} == {"needs_review", "ready_to_approve", "queued"}
    # Final attempt: the run completes with a block flag instead of retrying forever.
    with get_owner_engine().begin() as conn:
        conn.execute(text("UPDATE jobs SET run_at = now() - interval '1 minute', attempts = 2 WHERE status = 'queued'"))
    jobs.drain(db)
    db.expire_all()
    assert {r.status for r in db.scalars(select(VerificationRun))} == {"needs_review", "ready_to_approve"}
    assert db.scalars(select(Job).where(Job.status != "done")).all() == []


def test_failed_job_retries_then_fails_with_class_name_only(db):
    jobs.enqueue(db, "does_not_exist", max_attempts=2)
    db.commit()
    jobs.run_job(db, jobs.claim_next(db))
    job = db.scalars(select(Job)).one()
    assert job.status == "queued" and job.last_error == "KeyError" and job.run_at > datetime.now(timezone.utc)
    job.run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    jobs.run_job(db, jobs.claim_next(db))
    db.expire_all()
    assert db.scalars(select(Job)).one().status == "failed"


def test_stale_running_jobs_are_recovered(db):
    jobs.enqueue(db, "noop")
    db.commit()
    job = jobs.claim_next(db)
    with get_owner_engine().begin() as conn:
        conn.execute(text("UPDATE jobs SET locked_at = now() - interval '2 hours'"))
    jobs.recover_stale(db)
    db.expire_all()
    assert db.get(Job, job.id).status == "queued"


def test_december_rollover_queues_january_reverification_per_calendar_year_plan(seeded):
    from app.models import InsurancePlan

    db = seeded
    jobs.handle_rollover(db, Job(kind="rollover", payload={}), None)
    queued = db.scalars(select(Job).where(Job.kind == "rollover_plan")).all()
    january_plans = db.scalars(select(InsurancePlan).where(InsurancePlan.benefit_year_start_month == 1)).all()
    july_plan = db.scalars(select(InsurancePlan).where(InsurancePlan.benefit_year_start_month == 7)).one()
    assert len(queued) == len(january_plans) == 7
    assert july_plan.id not in {j.payload["plan_id"] for j in queued}
    assert all(j.run_at.month == 1 and j.run_at.day == 2 for j in queued)
    jobs.handle_rollover(db, Job(kind="rollover", payload={}), None)                 # idempotent
    assert len(db.scalars(select(Job).where(Job.kind == "rollover_plan")).all()) == 7
    # Running one plan's job creates runs for its members with upcoming appointments.
    from app.core.config import get_settings
    jobs.handle_rollover_plan(db, queued[0], get_settings())
    assert db.scalars(select(VerificationRun).where(VerificationRun.kind == "rollover")).all()


def test_retention_purges_raw_responses_and_documents_but_keeps_breakdowns(nightly, coordinator):
    from pathlib import Path

    from app.core.config import get_settings
    from app.models import AuditLog, BenefitBreakdown
    from tests.conftest import run_for

    db = nightly
    run = run_for(db, "Zielinski")
    coordinator.post(f"/api/runs/{run.id}/gap-fill/paste", json={"input_type": "portal", "text": "Waiting Periods\nBasic: None\n"})
    db.expire_all()
    doc = db.scalars(select(UploadedDocument)).one()
    stored = Path(doc.storage_path)
    assert stored.is_file()
    audit_before = len(db.scalars(select(AuditLog)).all())
    jobs.handle_purge(db, Job(kind="purge_retention", payload={}), get_settings())
    assert all(r.body is not None for r in db.scalars(select(RawResponse)) if r.outcome == "ok")   # too new to purge
    with get_owner_engine().begin() as conn:
        conn.execute(text("UPDATE raw_responses SET received_at = now() - interval '400 days'"))
        conn.execute(text("UPDATE uploaded_documents SET created_at = now() - interval '400 days'"))
    jobs.handle_purge(db, Job(kind="purge_retention", payload={}), get_settings())
    db.expire_all()
    assert all(r.body is None and r.purged_at for r in db.scalars(select(RawResponse)))
    assert db.scalars(select(UploadedDocument)).one().purged_at and not stored.exists()
    assert len(db.scalars(select(BenefitBreakdown)).all()) == 24
    assert len(db.scalars(select(AuditLog)).all()) == audit_before
