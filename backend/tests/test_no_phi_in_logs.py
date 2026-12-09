"""Runs the full pipeline and fails if any seeded name, DOB or member ID
appears anywhere in log output (including error paths)."""
import io
import logging
from datetime import date
from pathlib import Path

from sqlalchemy import select

from app import seed_data as sd
from app.core.logging import SafeFormatter, configure_logging, log_event, safe_exception
from tests.conftest import run_for

FIX = Path(__file__).resolve().parents[1] / "app" / "fixtures" / "extraction"


def forbidden_strings() -> set[str]:
    out: set[str] = set()
    for p in sd.PATIENTS:
        out |= {p.first, p.last, p.dob, p.member_id, p.subscriber_id}
        d = date.fromisoformat(p.dob)
        out |= {d.strftime("%m/%d/%Y"), d.strftime("%Y%m%d")}
        if p.subscriber:
            out |= {p.subscriber[0], p.subscriber[1], p.subscriber[2]}
    return {s for s in out if s}


def test_full_pipeline_logs_contain_no_phi(seeded, make_client, capsys):
    stream = io.StringIO()
    configure_logging("DEBUG")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        from app.cli import cmd_purge, cmd_run_nightly, cmd_run_refresh, cmd_run_today
        from app.core.db import SessionLocal
        from app.worker.jobs import drain, enqueue, schedule_due_jobs

        db = seeded
        assert cmd_run_nightly(None) == 0
        assert cmd_run_refresh(None) == 0
        assert cmd_run_today(None) == 0
        cmd_purge(None)
        with SessionLocal() as jobs_db:
            schedule_due_jobs(jobs_db)
            enqueue(jobs_db, "does_not_exist", {"run_id": 1}, max_attempts=1)
            jobs_db.commit()
            drain(jobs_db)

        coordinator = make_client().login("coordinator@leesburg.test")
        admin = make_client().login("admin@leesburg.test")
        db.expire_all()
        patient = sd.PATIENTS[13]
        run = run_for(db, patient.last)
        coordinator.get("/api/queue")
        coordinator.get(f"/api/runs/{run.id}")
        coordinator.get(f"/api/patients?q={patient.last}")              # search text must not be logged
        coordinator.get(f"/api/patients/{run.patient_id}")
        coordinator.post(f"/api/runs/{run.id}/gap-fill/paste",
                         json={"input_type": "trellis", "text": (FIX / "trellis_cigna.txt").read_text()})
        coordinator.post(f"/api/runs/{run.id}/fields", json={"path": "notes", "value": f"spoke to {patient.first}"})
        coordinator.post(f"/api/runs/{run.id}/fields", json={"path": "coinsurance.major", "value": patient.member_id})
        coordinator.post(f"/api/runs/{run.id}/approve", json={})
        coordinator.get(f"/api/runs/{run.id}/pdf")
        for url in ("/api/huddle", "/api/huddle?format=pdf", "/api/recall", "/api/recall?format=csv", "/api/year-end",
                    "/api/year-end?format=csv", "/api/metrics", "/api/scorecard", "/api/preauth"):
            assert coordinator.get(url).status_code == 200, url
        admin.get("/api/audit")
        make_client().client.post("/api/auth/login", json={"email": f"{patient.last}@example.test", "password": patient.member_id})

        # Error paths: an exception whose message carries PHI must not reach the log.
        try:
            raise ValueError(f"bad row for {patient.first} {patient.last} member {patient.member_id} dob {patient.dob}")
        except ValueError as exc:
            logging.getLogger("test").error("unhandled_error", exc_info=exc)
            assert patient.last not in str(safe_exception(exc))
        log_event(logging.getLogger("test"), "odd_call", name=f"{patient.first} {patient.last}", member=patient.member_id,
                  note="free text is dropped")
        from sqlalchemy import text as sql
        from sqlalchemy.exc import DBAPIError
        try:
            db.execute(sql("SELECT CAST(:v AS integer)"), {"v": patient.member_id})
        except DBAPIError as exc:
            db.rollback()
            logging.getLogger("test").error("db_error", exc_info=exc)   # driver message carries the value; the log must not
    finally:
        root.removeHandler(handler)
        configure_logging("INFO")

    captured = capsys.readouterr()
    output = stream.getvalue() + captured.out + captured.err
    assert output.count("\n") > 100, "expected a full run's worth of log lines"
    assert '"event": "request"' in output and '"event": "eligibility_response"' in output
    assert '"event": "job_failed"' in output and "KeyError" in output
    leaked = sorted(s for s in forbidden_strings() if s in output)
    where = [line[:160] if len(line) < 400 else line[max(0, line.find(leaked[0]) - 200):line.find(leaked[0])]
             for line in output.splitlines() if leaked and leaked[0] in line][:3]
    assert leaked == [], f"PHI leaked into logs ({len(leaked)} values); context with value removed: {where}"
    assert "free text is dropped" not in output and "[omitted]" in output


def test_exception_logging_drops_the_message():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    logger = logging.getLogger("unit")
    logger.addHandler(handler)
    try:
        try:
            raise RuntimeError("SECRET-VALUE-123")
        except RuntimeError as exc:
            logger.error("failed", exc_info=exc)
    finally:
        logger.removeHandler(handler)
    line = stream.getvalue()
    assert "RuntimeError" in line and "SECRET-VALUE-123" not in line and "test_no_phi_in_logs.py" in line


def test_log_event_keeps_ids_and_codes_only():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    logger = logging.getLogger("unit2")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        log_event(logger, "thing", run_id=7, status="needs_review", source="edi_271:stedi", who="Jane Q. Public",
                  member="SYN701918", member2="U3141592653", dob="1980-02-03", dob2="02031980")
    finally:
        logger.removeHandler(handler)
    line = stream.getvalue()
    assert '"run_id": 7' in line and "needs_review" in line and "edi_271:stedi" in line and "Jane" not in line
    assert not any(v in line for v in ("SYN701918", "U3141592653", "1980-02-03", "02031980"))
