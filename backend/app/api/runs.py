"""Exceptions queue, breakdown / diff view, gap fill, approval, PDF."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.extractor.base import INPUT_TYPES, pdf_to_text
from app.adapters.factory import get_eligibility_sources, get_extractor, get_pms
from app.api.deps import EDIT, VIEW, Principal, require
from app.breakdown import CATEGORIES, field_label
from app.cdt import FREQUENCY_GROUPS
from app.core import audit
from app.core.config import get_settings
from app.core.db import get_db
from app.models import (
    Appointment, GapFillTask, Patient, PreauthTask, VerificationRun,
)
from app.services import verification as svc
from app.services.pdf import render_breakdown_pdf
from app.services.views import preauth_json, run_detail, run_summary, snippet_text

router = APIRouter(prefix="/api", tags=["runs"])
MAX_PASTE_CHARS = 200_000


def _run(db: Session, principal: Principal, run_id: int) -> VerificationRun:
    run = db.get(VerificationRun, run_id)
    if run is None or run.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    return run


@router.get("/queue")
def queue(principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)) -> dict:
    """Home screen. Exceptions only; clean verifications wait under ready-to-approve."""
    runs = db.scalars(select(VerificationRun).where(
        VerificationRun.practice_id == principal.practice_id,
        VerificationRun.status.in_(("needs_review", "ready_to_approve", "error", "queued", "running")))).all()
    summaries = [run_summary(db, r) for r in runs]
    by_time = lambda s: s["appointment_at"] or "9999"  # noqa: E731
    reminder_days = int(svc.effective_setting(db, principal.practice_id, get_settings(), "preauth_reminder_days"))
    cutoff = datetime.now(timezone.utc) - timedelta(days=reminder_days)
    preauth = db.scalars(select(PreauthTask).where(
        PreauthTask.practice_id == principal.practice_id, PreauthTask.status.in_(("needed", "sent")))
        .order_by(PreauthTask.created_at)).all()
    return {
        "exceptions": sorted([s for s in summaries if s["status"] in ("needs_review", "error")], key=by_time),
        "ready": sorted([s for s in summaries if s["status"] == "ready_to_approve"], key=by_time),
        "in_progress": len([s for s in summaries if s["status"] in ("queued", "running")]),
        "preauth_open": [{**preauth_json(t), "overdue": t.created_at < cutoff} for t in preauth],
        "preauth_reminder_days": reminder_days,
    }


@router.get("/runs/{run_id}")
def get_run(run_id: int, principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)) -> dict:
    run = _run(db, principal, run_id)
    if run.review_opened_at is None and principal.user.role in EDIT and run.status in ("needs_review", "ready_to_approve"):
        run.review_opened_at = datetime.now(timezone.utc)
    audit.record(db, "view", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="verification_run", entity_id=run.id)
    detail = run_detail(db, run)
    db.commit()
    return detail


class ReviewTime(BaseModel):
    seconds: int = Field(ge=1, le=60)


@router.post("/runs/{run_id}/review-time")
def review_time(run_id: int, body: ReviewTime, principal: Principal = Depends(require(*EDIT)),
                db: Session = Depends(get_db)) -> dict:
    """Heartbeat while a reviewer has the run open and the tab is visible."""
    run = _run(db, principal, run_id)
    if run.status in ("needs_review", "ready_to_approve"):
        run.review_seconds = (run.review_seconds or 0) + body.seconds
        db.commit()
    return {"review_seconds": run.review_seconds}


class FieldEdit(BaseModel):
    path: str = Field(max_length=120)
    value: Any = None


def _valid_path(path: str) -> bool:
    if field_label(path) != path:
        head, _, tail = path.partition(".")
        if head in ("coinsurance", "waiting_period"):
            return tail in CATEGORIES
        if head == "frequency":
            return tail in FREQUENCY_GROUPS
        return True
    return False


def _coerce(path: str, value: Any) -> Any:
    """Validate a manual entry. Raises ValueError with a safe message."""
    if value is None or value == "":
        return None
    head = path.split(".", 1)[0]
    if head == "coinsurance":
        number = float(value)
        if not 0 <= number <= 100:
            raise ValueError("percent must be between 0 and 100")
        return int(number) if number.is_integer() else number
    if head == "waiting_period" or path in ("ortho.age_limit", "benefit_period.start_month"):
        number = int(value)
        if number < 0 or number > 120:
            raise ValueError("value out of range")
        return number
    if head in ("annual_max", "deductible", "ortho") and path != "deductible.applies_to":
        number = float(value)
        if number < 0 or number > 1_000_000:
            raise ValueError("amount out of range")
        return round(number, 2)
    if path in ("missing_tooth_clause", "cob.other_coverage") or head == "downgrade":
        if isinstance(value, bool):
            return value
        if str(value).lower() in ("yes", "true", "1"):
            return True
        if str(value).lower() in ("no", "false", "0"):
            return False
        raise ValueError("enter yes or no")
    if path in ("preauth.categories", "deductible.applies_to"):
        items = value if isinstance(value, list) else [v.strip() for v in str(value).split(",") if v.strip()]
        items = [str(v).lower().replace(" ", "_") for v in items]
        if any(v not in CATEGORIES for v in items):
            raise ValueError("unknown category")
        return sorted(set(items))
    if head == "frequency":
        if not isinstance(value, dict) or "count" not in value or value.get("period") not in (
                "months", "calendar_year", "benefit_year", "lifetime"):
            raise ValueError("frequency needs count and period")
        rule = {"count": int(value["count"]), "period": value["period"]}
        if value["period"] == "months":
            rule["months"] = int(value.get("months") or 0)
            if rule["months"] <= 0:
                raise ValueError("months must be positive")
        if value.get("age_max") not in (None, ""):
            rule["age_max"] = int(value["age_max"])
        return rule
    if head == "last_service" or path.endswith("_date"):
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date().isoformat()
    if path == "eligibility.status":
        if value not in ("active", "inactive"):
            raise ValueError("status must be active or inactive")
        return value
    return str(value)[:500]


@router.post("/runs/{run_id}/fields")
def edit_field(run_id: int, body: FieldEdit, principal: Principal = Depends(require(*EDIT)),
               db: Session = Depends(get_db)) -> dict:
    """Manual edit: source becomes "manual" and the change is audited."""
    run = _run(db, principal, run_id)
    if run.status not in ("needs_review", "ready_to_approve"):
        raise HTTPException(status_code=409, detail="run_not_editable")
    if not _valid_path(body.path):
        raise HTTPException(status_code=422, detail="unknown_field")
    try:
        value = _coerce(body.path, body.value)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail="invalid_value") from exc
    svc.manual_edit(db, run, body.path, value, principal.id, get_settings())
    db.commit()
    return run_detail(db, run)


class PasteBody(BaseModel):
    input_type: str
    text: str = Field(min_length=1, max_length=MAX_PASTE_CHARS)


@router.post("/runs/{run_id}/gap-fill/paste")
def gap_fill_paste(run_id: int, body: PasteBody, principal: Principal = Depends(require(*EDIT)),
                   db: Session = Depends(get_db)) -> dict:
    """Staff pasted portal text or a Trellis breakdown. Nothing is fetched."""
    run = _run(db, principal, run_id)
    if body.input_type not in ("trellis", "portal"):
        raise HTTPException(status_code=422, detail="input_type must be trellis or portal")
    settings = get_settings()
    document = svc.store_document(db, run, body.input_type, body.text.encode("utf-8"), "text/plain", principal.id, settings)
    result = svc.apply_extraction(db, run, body.input_type, body.text, document, get_extractor(settings), principal.id, settings)
    db.commit()
    return {**result, "run": run_detail(db, run)}


@router.post("/runs/{run_id}/gap-fill/upload")
async def gap_fill_upload(run_id: int, input_type: str = Form(...), file: UploadFile = File(...),
                          principal: Principal = Depends(require(*EDIT)), db: Session = Depends(get_db)) -> dict:
    """Upload a benefits PDF or a saved text file. Type and size are checked
    from the content itself, not the file name."""
    run = _run(db, principal, run_id)
    if input_type not in INPUT_TYPES:
        raise HTTPException(status_code=422, detail="unknown input_type")
    settings = get_settings()
    content = await file.read(settings.max_upload_bytes + 1)
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="file_too_large")
    if not content:
        raise HTTPException(status_code=422, detail="empty_file")
    if content[:5] == b"%PDF-":
        content_type = "application/pdf"
        try:
            text = pdf_to_text(content)
        except Exception:
            raise HTTPException(status_code=422, detail="unreadable_pdf")
    else:
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(status_code=415, detail="unsupported_file_type")
        if "\x00" in text:
            raise HTTPException(status_code=415, detail="unsupported_file_type")
        content_type = "text/plain"
    if input_type == "pdf" and content_type != "application/pdf":
        raise HTTPException(status_code=415, detail="not_a_pdf")
    document = svc.store_document(db, run, input_type, content, content_type, principal.id, settings)
    result = svc.apply_extraction(db, run, input_type, text, document, get_extractor(settings), principal.id, settings)
    db.commit()
    return {**result, "run": run_detail(db, run)}


@router.post("/gap-tasks/{task_id}/dismiss")
def dismiss_gap(task_id: int, principal: Principal = Depends(require(*EDIT)), db: Session = Depends(get_db)) -> dict:
    task = db.get(GapFillTask, task_id)
    if task is None or task.practice_id != principal.practice_id or task.status != "open":
        raise HTTPException(status_code=404, detail="not_found")
    svc.dismiss_gap_task(db, task, principal.id)
    db.commit()
    return run_detail(db, db.get(VerificationRun, task.run_id))


class ApproveBody(BaseModel):
    checked_fields: list[str] | None = None


@router.post("/runs/{run_id}/approve")
def approve(run_id: int, body: ApproveBody, principal: Principal = Depends(require(*EDIT)),
            db: Session = Depends(get_db)) -> dict:
    run = _run(db, principal, run_id)
    settings = get_settings()
    try:
        result = svc.approve_run(db, run, principal.id, body.checked_fields, get_pms(settings), settings)
    except svc.ApprovalBlocked as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    db.commit()
    return result


class BulkApproveBody(BaseModel):
    run_ids: list[int] = Field(max_length=200)


@router.post("/runs/bulk-approve")
def bulk_approve(body: BulkApproveBody, principal: Principal = Depends(require(*EDIT)),
                 db: Session = Depends(get_db)) -> dict:
    """Bulk approval is for clean verifications only (status ready_to_approve)."""
    settings = get_settings()
    pms = get_pms(settings)
    approved, skipped = [], []
    for run_id in body.run_ids:
        run = db.get(VerificationRun, run_id)
        if run is None or run.practice_id != principal.practice_id or run.status != "ready_to_approve":
            skipped.append(run_id)
            continue
        try:
            svc.approve_run(db, run, principal.id, None, pms, settings)
            db.commit()
            approved.append(run_id)
        except svc.ApprovalBlocked:
            db.rollback()
            skipped.append(run_id)
    return {"approved": approved, "skipped": skipped}


@router.get("/runs/{run_id}/pdf")
def run_pdf(run_id: int, principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)) -> Response:
    run = _run(db, principal, run_id)
    if run.pdf_path and Path(run.pdf_path).is_file():
        content = Path(run.pdf_path).read_bytes()
    else:
        content = render_breakdown_pdf(db, run)
    audit.record(db, "print", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="verification_run", entity_id=run.id, detail={"format": "pdf"})
    db.commit()
    return Response(content, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="breakdown-{run.id}.pdf"'})


@router.get("/snippets/{snippet_id}")
def snippet(snippet_id: int, principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)) -> dict:
    from app.models import SourceSnippet

    row = db.get(SourceSnippet, snippet_id)
    if row is None or row.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    return {"id": row.id, "text": snippet_text(db, snippet_id)}


class VerifyBody(BaseModel):
    appointment_id: int | None = None


@router.post("/patients/{patient_id}/verify")
def verify_now(patient_id: int, body: VerifyBody, principal: Principal = Depends(require(*VIEW)),
               db: Session = Depends(get_db)) -> dict:
    """On-demand verification for same-day and new patients. Runs now.
    Open to the front desk: it reads from the payer and writes nothing to Open Dental."""
    patient = db.get(Patient, patient_id)
    if patient is None or patient.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    appointment_id = body.appointment_id
    if appointment_id is not None:
        appointment = db.get(Appointment, appointment_id)
        if appointment is None or appointment.patient_id != patient.id:
            raise HTTPException(status_code=404, detail="not_found")
    else:
        upcoming = db.scalars(select(Appointment).where(
            Appointment.patient_id == patient.id,
            Appointment.starts_at >= datetime.now(timezone.utc) - timedelta(hours=12))
            .order_by(Appointment.starts_at)).first()
        appointment_id = upcoming.id if upcoming else None
    coverage = svc.primary_coverage(db, patient.id)
    if coverage is None:
        raise HTTPException(status_code=409, detail="no_coverage_on_file")
    settings = get_settings()
    run = svc.create_run(db, principal.practice_id, patient.id, coverage.id, appointment_id, "on_demand")
    audit.record(db, "run_requested", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="verification_run", entity_id=run.id)
    svc.execute_run(db, run, get_pms(settings), get_eligibility_sources(settings), settings)
    db.commit()
    return {"run_id": run.id, "status": run.status}
