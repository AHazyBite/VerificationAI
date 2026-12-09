"""Patients, pre-auth tracker, recall list, year-end list, huddle sheet,
metrics, scorecard, and admin settings."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import ADMIN, EDIT, VIEW, Principal, require
from app.cdt import cdt_name
from app.core import audit, security
from app.core.config import get_settings
from app.core.db import get_db
from app.core.timeutil import local_dt, today_local
from app.models import (
    Appointment, AuditLog, Patient, PatientCoverage, Payer, Practice, PreauthTask,
    TreatmentPlannedProcedure, User, VerificationRun,
)
from app.services import reports
from app.services import verification as svc
from app.services.pdf import render_huddle_pdf
from app.services.views import preauth_json, run_summary

router = APIRouter(prefix="/api", tags=["office"])

PRACTICE_SETTING_KEYS = {
    "primary_days_min": (1, 60), "primary_days_max": (1, 60), "plan_cache_ttl_days": (1, 365),
    "retention_days": (30, 3650), "preauth_reminder_days": (1, 90), "yearend_min_remaining": (0, 100000),
}


def _csv_response(filename: str, header: list[str], rows: list[list]) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        # Guard against spreadsheet formula injection.
        writer.writerow([("'" + c) if isinstance(c, str) and c[:1] in "=+-@" else c for c in row])
    return Response(buffer.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# --------------------------------------------------------------------------- patients
@router.get("/patients")
def list_patients(q: str = Query("", max_length=80), principal: Principal = Depends(require(*VIEW)),
                  db: Session = Depends(get_db)) -> list[dict]:
    query = select(Patient).where(Patient.practice_id == principal.practice_id)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.where(or_(Patient.last_name.ilike(like), Patient.first_name.ilike(like)))
    patients = db.scalars(query.order_by(Patient.last_name, Patient.first_name).limit(200)).all()
    latest = reports.latest_breakdowns(db, principal.practice_id)
    out = []
    for p in patients:
        run = latest[p.id][1] if p.id in latest else None
        cov = svc.primary_coverage(db, p.id)
        out.append({"id": p.id, "name": f"{p.last_name}, {p.first_name}",
                    "payer_name": cov.plan.payer_name if cov else None,
                    "last_run_id": run.id if run else None, "last_status": run.status if run else None})
    return out


@router.get("/patients/{patient_id}")
def get_patient(patient_id: int, principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)) -> dict:
    patient = db.get(Patient, patient_id)
    if patient is None or patient.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    coverages = db.scalars(select(PatientCoverage).where(PatientCoverage.patient_id == patient.id)
                           .order_by(PatientCoverage.ordinal)).all()
    appointments = db.scalars(select(Appointment).where(Appointment.patient_id == patient.id)
                              .order_by(Appointment.starts_at.desc()).limit(20)).all()
    runs = db.scalars(select(VerificationRun).where(VerificationRun.patient_id == patient.id)
                      .order_by(VerificationRun.id.desc()).limit(20)).all()
    preauth = db.scalars(select(PreauthTask).where(PreauthTask.patient_id == patient.id)
                         .order_by(PreauthTask.id.desc())).all()
    planned = db.scalars(select(TreatmentPlannedProcedure).where(TreatmentPlannedProcedure.patient_id == patient.id)).all()
    audit.record(db, "view", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="patient", entity_id=patient.id)
    db.commit()
    return {
        "id": patient.id, "name": f"{patient.last_name}, {patient.first_name}",
        # Member IDs are masked on screen; the full value is only used in the 270.
        "coverages": [{"ordinal": c.ordinal, "payer_name": c.plan.payer_name, "plan_name": c.plan.plan_name,
                       "group_number": c.plan.group_number, "relationship": c.relationship_to_subscriber,
                       "member_id_masked": ("•••" + c.member_id[-4:]) if c.member_id else None,
                       "effective_date": c.effective_date.isoformat() if c.effective_date else None,
                       "termination_date": c.termination_date.isoformat() if c.termination_date else None}
                      for c in coverages],
        "appointments": [{"id": a.id, "starts_at": local_dt(a.starts_at).isoformat(), "provider": a.provider,
                          "codes": [p["code"] for p in a.procedures]} for a in appointments],
        "runs": [{"run_id": r.id, "status": r.status, "kind": r.kind, "appointment_id": r.appointment_id,
                  "queued_at": r.queued_at.isoformat()} for r in runs],
        "preauth": [preauth_json(t) for t in preauth],
        "treatment_plan": [{"code": t.cdt_code, "description": cdt_name(t.cdt_code), "tooth": t.tooth,
                            "fee": t.fee, "scheduled": t.is_scheduled} for t in planned],
    }


# --------------------------------------------------------------------------- pre-auth tracker
@router.get("/preauth")
def list_preauth(status: str | None = None, principal: Principal = Depends(require(*VIEW)),
                 db: Session = Depends(get_db)) -> dict:
    query = select(PreauthTask).where(PreauthTask.practice_id == principal.practice_id)
    if status == "open":
        query = query.where(PreauthTask.status.in_(("needed", "sent")))
    elif status:
        query = query.where(PreauthTask.status == status)
    tasks = db.scalars(query.order_by(PreauthTask.created_at.desc()).limit(500)).all()
    reminder_days = int(svc.effective_setting(db, principal.practice_id, get_settings(), "preauth_reminder_days"))
    cutoff = datetime.now(timezone.utc) - timedelta(days=reminder_days)
    users = {u.id: u.display_name for u in db.scalars(select(User).where(User.practice_id == principal.practice_id))}
    return {"reminder_days": reminder_days,
            "users": [{"id": i, "name": n} for i, n in users.items()],
            "tasks": [{**preauth_json(t), "owner_name": users.get(t.owner_id),
                       "overdue": t.status in ("needed", "sent") and t.created_at < cutoff} for t in tasks]}


class PreauthUpdate(BaseModel):
    status: str | None = None
    owner_id: int | None = None
    sent_on: date | None = None
    decided_on: date | None = None
    expires_on: date | None = None
    notes: str | None = Field(default=None, max_length=2000)


@router.patch("/preauth/{task_id}")
def update_preauth(task_id: int, body: PreauthUpdate, principal: Principal = Depends(require(*EDIT)),
                   db: Session = Depends(get_db)) -> dict:
    """Tracks status only. The tool never submits a pre-authorization."""
    task = db.get(PreauthTask, task_id)
    if task is None or task.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    changes = body.model_dump(exclude_unset=True)
    if "status" in changes and changes["status"] not in ("needed", "sent", "approved", "denied", "expired"):
        raise HTTPException(status_code=422, detail="invalid_status")
    if changes.get("owner_id") is not None:
        owner = db.get(User, changes["owner_id"])
        if owner is None or owner.practice_id != principal.practice_id:
            raise HTTPException(status_code=422, detail="invalid_owner")
    for key, value in changes.items():
        setattr(task, key, value)
    if changes.get("status") == "sent" and task.sent_on is None:
        task.sent_on = today_local()
    if changes.get("status") in ("approved", "denied") and task.decided_on is None:
        task.decided_on = today_local()
    audit.record(db, "preauth_update", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="preauth_task", entity_id=task.id,
                 detail={"changed": sorted(k for k in changes if k != "notes"), "status": task.status})
    db.flush()
    # Flags and queue status depend on pre-auth state: re-evaluate open runs.
    for run in db.scalars(select(VerificationRun).where(
            VerificationRun.patient_id == task.patient_id,
            VerificationRun.status.in_(("needs_review", "ready_to_approve")))):
        svc.evaluate_run(db, run)
    db.commit()
    return preauth_json(task)


# --------------------------------------------------------------------------- lists
@router.get("/recall")
def recall(start: date | None = None, end: date | None = None, format: str = "json",
           principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)):
    rows = reports.recall_list(db, principal.practice_id, start, end)
    if format == "csv":
        audit.record(db, "export", user_id=principal.id, practice_id=principal.practice_id,
                     entity_type="recall_list", detail={"rows": len(rows)})
        db.commit()
        return _csv_response("recall-eligibility.csv",
                             ["Patient", "Service", "Limit", "Last code", "Last service", "Next eligible"],
                             [[r["patient_name"], r["service"], r["limit"], r["last_code"], r["last_service"],
                               r["next_eligible"]] for r in rows])
    return rows


@router.get("/year-end")
def year_end(min_remaining: float | None = Query(None, ge=0), format: str = "json",
             principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)):
    threshold = min_remaining if min_remaining is not None else float(
        svc.effective_setting(db, principal.practice_id, get_settings(), "yearend_min_remaining"))
    rows = reports.year_end_list(db, principal.practice_id, threshold)
    if format == "csv":
        audit.record(db, "export", user_id=principal.id, practice_id=principal.practice_id,
                     entity_type="year_end_list", detail={"rows": len(rows)})
        db.commit()
        return _csv_response(
            "year-end-benefits.csv",
            ["Patient", "Payer", "Remaining annual max", "Benefit year ends", "Unscheduled procedures", "Treatment total"],
            [[r["patient_name"], r["payer_name"] or "", r["remaining"] if r["remaining"] is not None else "Not verified",
              r["benefit_year_ends"] or "", " ".join(p["code"] for p in r["procedures"]), r["treatment_total"]]
             for r in rows])
    return {"min_remaining": threshold, "rows": rows}


@router.get("/huddle")
def huddle(day: date | None = None, format: str = "json",
           principal: Principal = Depends(require(*VIEW)), db: Session = Depends(get_db)):
    day = day or today_local()
    rows = reports.huddle_rows(db, principal.practice_id, day)
    if format == "pdf":
        practice = db.get(Practice, principal.practice_id)
        audit.record(db, "print", user_id=principal.id, practice_id=principal.practice_id,
                     entity_type="huddle_sheet", detail={"day": day.isoformat(), "rows": len(rows)})
        db.commit()
        pdf = render_huddle_pdf(practice.name, day.strftime("%A, %B %d, %Y"), rows)
        return Response(pdf, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="huddle-{day.isoformat()}.pdf"'})
    return {"day": day.isoformat(), "rows": rows}


@router.get("/metrics")
def get_metrics(weeks: int = Query(8, ge=1, le=52), principal: Principal = Depends(require(*VIEW)),
                db: Session = Depends(get_db)) -> dict:
    return reports.metrics(db, principal.practice_id, weeks)


@router.get("/scorecard")
def scorecard(weeks: int = Query(8, ge=1, le=52), principal: Principal = Depends(require(*VIEW)),
              db: Session = Depends(get_db)) -> list[dict]:
    return reports.payer_scorecard(db, principal.practice_id, weeks)


# --------------------------------------------------------------------------- admin
@router.get("/settings")
def get_practice_settings(principal: Principal = Depends(require(*ADMIN)), db: Session = Depends(get_db)) -> dict:
    settings = get_settings()
    practice = db.get(Practice, principal.practice_id)
    payers = db.scalars(select(Payer).where(Payer.practice_id == principal.practice_id).order_by(Payer.name)).all()
    return {
        "practice": practice.name,
        "values": {k: svc.effective_setting(db, practice.id, settings, k) for k in PRACTICE_SETTING_KEYS},
        "limits": {k: list(v) for k, v in PRACTICE_SETTING_KEYS.items()},
        "adapters": {"pms": settings.pms_adapter, "eligibility": settings.eligibility_adapter,
                     "eligibility_fallback": settings.eligibility_fallback, "extractor": settings.extractor,
                     "od_write_enabled": settings.od_write_enabled},
        "nightly_hour": settings.nightly_hour, "timezone": settings.timezone,
        "payers": [{"id": p.id, "payer_id": p.payer_id, "name": p.name, "extra_stcs": p.extra_stcs} for p in payers],
    }


class SettingsBody(BaseModel):
    values: dict[str, float]


@router.put("/settings")
def put_practice_settings(body: SettingsBody, principal: Principal = Depends(require(*ADMIN)),
                          db: Session = Depends(get_db)) -> dict:
    practice = db.get(Practice, principal.practice_id)
    updated = dict(practice.settings or {})
    for key, value in body.values.items():
        if key not in PRACTICE_SETTING_KEYS:
            raise HTTPException(status_code=422, detail="unknown_setting")
        low, high = PRACTICE_SETTING_KEYS[key]
        if not low <= value <= high:
            raise HTTPException(status_code=422, detail="value_out_of_range")
        updated[key] = value if key == "yearend_min_remaining" else int(value)
    if updated.get("primary_days_min", 0) > updated.get("primary_days_max", 10 ** 6):
        raise HTTPException(status_code=422, detail="value_out_of_range")
    practice.settings = updated
    audit.record(db, "settings_change", user_id=principal.id, practice_id=practice.id,
                 entity_type="practice", entity_id=practice.id, detail={"values": body.values})
    db.commit()
    return {"ok": True}


class PayerBody(BaseModel):
    extra_stcs: list[str] = Field(max_length=12)


@router.patch("/payers/{payer_row_id}")
def update_payer(payer_row_id: int, body: PayerBody, principal: Principal = Depends(require(*ADMIN)),
                 db: Session = Depends(get_db)) -> dict:
    """Which extra service type codes to send with 35 for this payer."""
    from app.adapters.eligibility.base import CATEGORY_STCS

    payer = db.get(Payer, payer_row_id)
    if payer is None or payer.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    if any(code not in CATEGORY_STCS for code in body.extra_stcs):
        raise HTTPException(status_code=422, detail="unknown_service_type_code")
    payer.extra_stcs = list(dict.fromkeys(body.extra_stcs))
    audit.record(db, "settings_change", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="payer", entity_id=payer.id, detail={"extra_stcs": payer.extra_stcs})
    db.commit()
    return {"ok": True}


@router.get("/users")
def list_users(principal: Principal = Depends(require(*ADMIN)), db: Session = Depends(get_db)) -> list[dict]:
    users = db.scalars(select(User).where(User.practice_id == principal.practice_id).order_by(User.email)).all()
    return [{"id": u.id, "email": u.email, "name": u.display_name, "role": u.role, "is_active": u.is_active,
             "mfa_enrolled": u.totp_confirmed, "locked": security.is_locked(u)} for u in users]


class NewUser(BaseModel):
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    name: str = Field(min_length=1, max_length=120)
    role: str
    password: str = Field(max_length=200)


@router.post("/users")
def create_user(body: NewUser, principal: Principal = Depends(require(*ADMIN)), db: Session = Depends(get_db)) -> dict:
    if body.role not in security.ROLES:
        raise HTTPException(status_code=422, detail="invalid_role")
    problem = security.validate_password(body.password)
    if problem:
        raise HTTPException(status_code=422, detail=problem)
    email = body.email.strip().lower()
    if db.scalars(select(User).where(User.email == email)).first():
        raise HTTPException(status_code=409, detail="email_in_use")
    user = User(practice_id=principal.practice_id, email=email, display_name=body.name, role=body.role,
                password_hash=security.hash_password(body.password))
    db.add(user)
    db.flush()
    audit.record(db, "user_change", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="user", entity_id=user.id, detail={"created": True, "role": body.role})
    db.commit()
    return {"id": user.id}


class UserUpdate(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    unlock: bool | None = None
    reset_mfa: bool | None = None


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, principal: Principal = Depends(require(*ADMIN)),
                db: Session = Depends(get_db)) -> dict:
    user = db.get(User, user_id)
    if user is None or user.practice_id != principal.practice_id:
        raise HTTPException(status_code=404, detail="not_found")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("role") is not None:
        if changes["role"] not in security.ROLES:
            raise HTTPException(status_code=422, detail="invalid_role")
        user.role = changes["role"]
    if changes.get("is_active") is not None:
        if user.id == principal.id and not changes["is_active"]:
            raise HTTPException(status_code=409, detail="cannot_deactivate_self")
        user.is_active = changes["is_active"]
    if changes.get("unlock"):
        user.locked_until, user.failed_attempts = None, 0
    if changes.get("reset_mfa"):
        user.totp_secret, user.totp_confirmed = None, False
    if user.id != principal.id:
        security.end_all_sessions(db, user.id)  # changes take effect immediately
    audit.record(db, "user_change", user_id=principal.id, practice_id=principal.practice_id,
                 entity_type="user", entity_id=user.id, detail={"changed": sorted(changes)})
    db.commit()
    return {"ok": True}


@router.get("/audit")
def audit_log(limit: int = Query(200, ge=1, le=1000), principal: Principal = Depends(require(*ADMIN)),
              db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(AuditLog).where(AuditLog.practice_id == principal.practice_id)
                      .order_by(AuditLog.id.desc()).limit(limit)).all()
    users = {u.id: u.display_name for u in db.scalars(select(User).where(User.practice_id == principal.practice_id))}
    ok, bad_id = audit.verify_chain(db)
    return {"chain_ok": ok, "first_bad_row": bad_id,
            "rows": [{"id": r.id, "ts": r.ts.isoformat(), "user": users.get(r.user_id), "action": r.action,
                      "entity_type": r.entity_type, "entity_id": r.entity_id, "detail": r.detail} for r in rows]}
