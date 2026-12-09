"""Postgres-backed job queue. No Redis, no broker.

Workers claim jobs with SELECT ... FOR UPDATE SKIP LOCKED, so several
workers can run without taking the same job.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.adapters.factory import get_eligibility_sources, get_pms
from app.core.config import Settings, get_settings
from app.core.logging import log_event
from app.core.timeutil import day_bounds, today_local
from app.models import (
    Appointment, InsurancePlan, Job, PatientCoverage, Practice, RawResponse, SourceSnippet,
    UploadedDocument, VerificationRun,
)
from app.services import sync
from app.services.verification import create_run, effective_setting, execute_run, primary_coverage

logger = logging.getLogger("jobs")
RETRY_BACKOFF_MINUTES = [1, 5, 30]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue(db: Session, kind: str, payload: dict | None = None, run_at: datetime | None = None,
            dedupe_key: str | None = None, max_attempts: int = 3) -> int | None:
    stmt = insert(Job).values(kind=kind, payload=payload or {}, run_at=run_at or _now(),
                              dedupe_key=dedupe_key, max_attempts=max_attempts, status="queued")
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(index_elements=["dedupe_key"])
    result = db.execute(stmt.returning(Job.id))
    row = result.first()
    return row[0] if row else None


def claim_next(db: Session) -> Job | None:
    job = db.scalars(
        select(Job).where(Job.status == "queued", Job.run_at <= _now())
        .order_by(Job.run_at, Job.id).limit(1).with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)).first()
    if job is None:
        return None
    job.status, job.locked_at, job.attempts = "running", _now(), job.attempts + 1
    db.commit()
    return job


# --------------------------------------------------------------------------- handlers
def _practices(db: Session) -> list[Practice]:
    return list(db.scalars(select(Practice)))


def _has_run(db: Session, appointment_id: int, kinds: tuple[str, ...], since: datetime | None = None) -> bool:
    query = select(VerificationRun.id).where(VerificationRun.appointment_id == appointment_id,
                                             VerificationRun.kind.in_(kinds),
                                             VerificationRun.status != "superseded")
    if since is not None:
        query = query.where(VerificationRun.queued_at >= since)
    return db.scalars(query).first() is not None


def queue_runs_for_window(db: Session, settings: Settings, start: date, end: date, kind: str,
                          today: date | None = None, inline: bool = False) -> list[int]:
    """Sync the schedule for [start, end] and create a run per appointment
    that does not have one yet. Returns run IDs."""
    pms = get_pms(settings)
    run_ids: list[int] = []
    for practice in _practices(db):
        for appointment_id in sync.sync_schedule(db, practice.id, pms, start, end):
            appointment = db.get(Appointment, appointment_id)
            coverage = primary_coverage(db, appointment.patient_id)
            if coverage is None:
                continue  # no insurance on file: nothing to verify
            if kind == "primary" and _has_run(db, appointment_id, ("primary", "on_demand", "refresh", "rollover")):
                continue
            if kind == "refresh" and _has_run(db, appointment_id, ("refresh",), since=_now() - timedelta(hours=20)):
                continue
            run = create_run(db, practice.id, appointment.patient_id, coverage.id, appointment_id, kind)
            run_ids.append(run.id)
            if not inline:
                enqueue(db, "verify_run", {"run_id": run.id}, dedupe_key=f"verify:{run.id}")
    db.commit()
    return run_ids


def handle_nightly_primary(db: Session, job: Job, settings: Settings) -> None:
    today = today_local()
    start = today + timedelta(days=int(settings.primary_days_min))
    end = today + timedelta(days=int(settings.primary_days_max))
    ids = queue_runs_for_window(db, settings, start, end, "primary", today)
    log_event(logger, "nightly_primary_queued", runs=len(ids))


def handle_nightly_refresh(db: Session, job: Job, settings: Settings) -> None:
    tomorrow = today_local() + timedelta(days=1)
    ids = queue_runs_for_window(db, settings, tomorrow, tomorrow, "refresh")
    log_event(logger, "nightly_refresh_queued", runs=len(ids))


def handle_verify_run(db: Session, job: Job, settings: Settings) -> str | None:
    run = db.get(VerificationRun, job.payload["run_id"])
    if run is None or run.status not in ("queued", "running"):
        return None
    final = job.attempts >= job.max_attempts
    result = execute_run(db, run, get_pms(settings), get_eligibility_sources(settings), settings,
                         final_attempt=final)
    db.commit()
    return result


def handle_rollover(db: Session, job: Job, settings: Settings) -> None:
    """In December: queue re-verification, dated January 2, for every plan
    whose benefit year renews January 1."""
    today = today_local()
    run_at = datetime(today.year + 1, 1, 2, 6, 0, tzinfo=timezone.utc)
    plans = db.scalars(select(InsurancePlan).where(InsurancePlan.benefit_year_start_month == 1)).all()
    for plan in plans:
        enqueue(db, "rollover_plan", {"plan_id": plan.id}, run_at=run_at,
                dedupe_key=f"rollover:{today.year + 1}:{plan.id}")
    db.commit()
    log_event(logger, "rollover_queued", plans=len(plans))


def handle_rollover_plan(db: Session, job: Job, settings: Settings) -> None:
    plan = db.get(InsurancePlan, job.payload["plan_id"])
    if plan is None:
        return
    start, _ = day_bounds(today_local())
    coverages = db.scalars(select(PatientCoverage).where(PatientCoverage.plan_id == plan.id,
                                                         PatientCoverage.ordinal == 1)).all()
    created = 0
    for cov in coverages:
        appointment = db.scalars(select(Appointment).where(
            Appointment.patient_id == cov.patient_id, Appointment.starts_at >= start)
            .order_by(Appointment.starts_at)).first()
        if appointment is None and created > 0:
            continue  # one representative member is enough to refresh the plan cache
        run = create_run(db, plan.practice_id, cov.patient_id, cov.id, appointment.id if appointment else None, "rollover")
        enqueue(db, "verify_run", {"run_id": run.id}, dedupe_key=f"verify:{run.id}")
        created += 1
    db.commit()
    log_event(logger, "rollover_plan_queued", plan_id=plan.id, runs=created)


def handle_purge(db: Session, job: Job, settings: Settings) -> None:
    """Retention: purge raw 271s and uploaded documents after N days.
    Breakdowns and the audit log are kept."""
    from pathlib import Path

    counts = {"raw": 0, "docs": 0}
    for practice in _practices(db):
        days = int(effective_setting(db, practice.id, settings, "retention_days"))
        cutoff = _now() - timedelta(days=days)
        for raw in db.scalars(select(RawResponse).where(
                RawResponse.practice_id == practice.id, RawResponse.received_at < cutoff,
                RawResponse.purged_at.is_(None))):
            raw.body, raw.raw_text, raw.purged_at = None, None, _now()
            counts["raw"] += 1
        for doc in db.scalars(select(UploadedDocument).where(
                UploadedDocument.practice_id == practice.id, UploadedDocument.created_at < cutoff,
                UploadedDocument.purged_at.is_(None))):
            if doc.storage_path:
                Path(doc.storage_path).unlink(missing_ok=True)
            for snippet in db.scalars(select(SourceSnippet).where(SourceSnippet.document_id == doc.id)):
                snippet.text = "[purged]"
            doc.storage_path, doc.purged_at = None, _now()
            counts["docs"] += 1
    db.commit()
    log_event(logger, "retention_purge", raw_responses=counts["raw"], documents=counts["docs"])


HANDLERS = {
    "nightly_primary": handle_nightly_primary,
    "nightly_refresh": handle_nightly_refresh,
    "verify_run": handle_verify_run,
    "rollover": handle_rollover,
    "rollover_plan": handle_rollover_plan,
    "purge_retention": handle_purge,
}


def run_job(db: Session, job: Job, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    handler = HANDLERS.get(job.kind)
    try:
        if handler is None:
            raise KeyError("unknown job kind")
        result = handler(db, job, settings)
        job = db.get(Job, job.id)
        if result == "retry":
            delay = RETRY_BACKOFF_MINUTES[min(job.attempts - 1, len(RETRY_BACKOFF_MINUTES) - 1)]
            job.status, job.run_at = "queued", _now() + timedelta(minutes=delay)
            log_event(logger, "job_retry_scheduled", job_id=job.id, kind=job.kind, attempt=job.attempts)
        else:
            job.status, job.finished_at = "done", _now()
        db.commit()
    except Exception as exc:
        db.rollback()
        job = db.get(Job, job.id)
        job.last_error = type(exc).__name__[:120]
        if job.attempts < job.max_attempts:
            job.status, job.run_at = "queued", _now() + timedelta(minutes=RETRY_BACKOFF_MINUTES[job.attempts - 1])
        else:
            job.status, job.finished_at = "failed", _now()
            run_id = (job.payload or {}).get("run_id")
            if job.kind == "verify_run" and run_id:
                run = db.get(VerificationRun, run_id)
                if run is not None and run.status in ("queued", "running"):
                    run.status, run.error_code = "error", type(exc).__name__[:60]
        db.commit()
        logger.error("job_failed", exc_info=exc, extra={"fields": {"job_id": job.id, "kind": job.kind}})


def drain(db: Session, settings: Settings | None = None, limit: int = 10_000) -> int:
    """Run queued jobs that are due until none are left. Returns how many ran."""
    count = 0
    while count < limit:
        job = claim_next(db)
        if job is None:
            return count
        run_job(db, job, settings)
        count += 1
    return count


def schedule_due_jobs(db: Session, settings: Settings | None = None, now_local: datetime | None = None) -> None:
    """Called every minute by the worker. Dedupe keys make this idempotent."""
    from app.core.timeutil import tz

    settings = settings or get_settings()
    now_local = now_local or datetime.now(tz())
    if now_local.hour < settings.nightly_hour:
        return
    day = now_local.date().isoformat()
    enqueue(db, "nightly_primary", dedupe_key=f"nightly_primary:{day}")
    enqueue(db, "nightly_refresh", dedupe_key=f"nightly_refresh:{day}")
    enqueue(db, "purge_retention", dedupe_key=f"purge:{day}")
    if now_local.month == 12:
        enqueue(db, "rollover", dedupe_key=f"rollover:{now_local.year}")
    db.commit()


def recover_stale(db: Session, minutes: int = 30) -> None:
    """Jobs left 'running' by a crashed worker go back to the queue."""
    db.execute(text("UPDATE jobs SET status='queued' WHERE status='running' AND locked_at < :cutoff"),
               {"cutoff": _now() - timedelta(minutes=minutes)})
    db.commit()
