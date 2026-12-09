"""Lists and metrics built from the same verification data:
recall eligibility, year-end benefits, daily huddle sheet, metrics, payer scorecard."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.breakdown import BenefitBreakdown, field_label
from app.cdt import cdt_name
from app.core.timeutil import day_bounds, local_dt, today_local
from app.models import (
    Appointment, BenefitBreakdown as BreakdownRow, Estimate, FieldSource, Flag, GapFillTask,
    InsurancePlan, Patient, PatientCoverage, PreauthTask, RawResponse, TreatmentPlannedProcedure,
    VerificationRun,
)
from app.rules.engine import add_months, benefit_year_start, latest_service_in_group, next_eligible_date
from app.services.views import SOURCE_LABELS, display_value

RECALL_GROUPS = {"exam": "Exam", "prophy": "Cleaning", "bitewings": "Bitewings", "fmx_pano": "FMX / pano",
                 "fluoride": "Fluoride", "sealant": "Sealants", "perio_maintenance": "Perio maintenance"}
STATUS_LABELS = {"queued": "Queued", "running": "Running", "needs_review": "Needs review",
                 "ready_to_approve": "Ready to approve", "approved": "Verified", "error": "Error",
                 None: "Not verified"}


def latest_breakdowns(db: Session, practice_id: int) -> dict[int, tuple[BreakdownRow, VerificationRun]]:
    """Most recent breakdown per patient (superseded runs excluded)."""
    rows = db.execute(
        select(BreakdownRow, VerificationRun).join(VerificationRun, VerificationRun.id == BreakdownRow.run_id)
        .where(BreakdownRow.practice_id == practice_id, VerificationRun.status != "superseded")
        .order_by(BreakdownRow.id)).all()
    return {row.patient_id: (row, run) for row, run in rows}


def recall_list(db: Session, practice_id: int, start: date | None, end: date | None) -> list[dict]:
    out = []
    patients = {p.id: p for p in db.scalars(select(Patient).where(Patient.practice_id == practice_id))}
    for patient_id, (row, run) in latest_breakdowns(db, practice_id).items():
        bd = BenefitBreakdown.from_json(row.data)
        if bd.get("eligibility.status") != "active":
            continue
        start_month = int(bd.get("benefit_period.start_month") or 1)
        patient = patients[patient_id]
        for group, label in RECALL_GROUPS.items():
            rule = bd.get(f"frequency.{group}")
            last = latest_service_in_group(bd, group)
            if not isinstance(rule, dict) or last is None:
                continue
            eligible = next_eligible_date(rule, last[1], start_month)
            if eligible is None:
                continue
            if (start and eligible < start) or (end and eligible > end):
                continue
            out.append({
                "patient_id": patient_id, "patient_name": f"{patient.last_name}, {patient.first_name}",
                "service": label, "group": group, "limit": display_value(f"frequency.{group}", rule),
                "last_code": last[0], "last_service": last[1].isoformat(),
                "next_eligible": eligible.isoformat(), "run_id": run.id,
                "verified_on": run.queued_at.date().isoformat() if run.queued_at else None,
            })
    return sorted(out, key=lambda r: (r["next_eligible"], r["patient_name"]))


def year_end_list(db: Session, practice_id: int, min_remaining: float, today: date | None = None) -> list[dict]:
    today = today or today_local()
    latest = latest_breakdowns(db, practice_id)
    unscheduled = defaultdict(list)
    for proc in db.scalars(select(TreatmentPlannedProcedure).where(
            TreatmentPlannedProcedure.practice_id == practice_id,
            TreatmentPlannedProcedure.is_scheduled.is_(False))):
        unscheduled[proc.patient_id].append(proc)
    patients = {p.id: p for p in db.scalars(select(Patient).where(Patient.id.in_(list(unscheduled) or [0])))}
    out = []
    for patient_id, procs in unscheduled.items():
        patient = patients[patient_id]
        base = {
            "patient_id": patient_id, "patient_name": f"{patient.last_name}, {patient.first_name}",
            "procedures": [{"code": p.cdt_code, "description": cdt_name(p.cdt_code), "tooth": p.tooth, "fee": p.fee} for p in procs],
            "treatment_total": round(sum(p.fee for p in procs), 2),
        }
        if patient_id not in latest:
            out.append({**base, "remaining": None, "payer_name": None, "benefit_year_ends": None,
                        "run_id": None, "verified": False})
            continue
        row, run = latest[patient_id]
        bd = BenefitBreakdown.from_json(row.data)
        remaining = bd.get("annual_max.remaining")
        if bd.get("eligibility.status") != "active" or remaining is None or float(remaining) < min_remaining:
            continue
        plan = db.get(InsurancePlan, row.plan_id)
        year_end = add_months(benefit_year_start(today, plan.benefit_year_start_month), 12) - timedelta(days=1)
        out.append({**base, "remaining": float(remaining), "payer_name": plan.payer_name,
                    "benefit_year_ends": year_end.isoformat(), "run_id": run.id, "verified": True})
    return sorted(out, key=lambda r: (r["remaining"] is None, -(r["remaining"] or 0)))


def huddle_rows(db: Session, practice_id: int, day: date) -> list[dict]:
    start, end = day_bounds(day)
    appointments = db.scalars(select(Appointment).where(
        Appointment.practice_id == practice_id, Appointment.starts_at >= start,
        Appointment.starts_at < end).order_by(Appointment.starts_at)).all()
    out = []
    for apt in appointments:
        run = db.scalars(select(VerificationRun).where(
            VerificationRun.appointment_id == apt.id, VerificationRun.status != "superseded")
            .order_by(VerificationRun.id.desc())).first()
        cov = db.scalars(select(PatientCoverage).where(PatientCoverage.patient_id == apt.patient_id)
                         .order_by(PatientCoverage.ordinal)).first()
        flags, portion = [], None
        if run is not None:
            flags = db.scalars(select(Flag).where(Flag.run_id == run.id, Flag.severity.in_(("block", "warn")))).all()
            estimate = db.scalars(select(Estimate).where(Estimate.run_id == run.id)).first()
            if estimate and estimate.patient_total is not None:
                portion = float(estimate.patient_total)
        preauth = db.scalars(select(PreauthTask).where(
            PreauthTask.patient_id == apt.patient_id, PreauthTask.status.in_(("needed", "sent")))).all()
        out.append({
            "appointment_id": apt.id, "time": local_dt(apt.starts_at).strftime("%I:%M %p").lstrip("0"),
            "patient_id": apt.patient_id,
            "patient_name": f"{apt.patient.last_name}, {apt.patient.first_name}",
            "is_new_patient": apt.is_new_patient, "provider": apt.provider,
            "codes": [p["code"] for p in apt.procedures],
            "payer_name": cov.plan.payer_name if cov else None,
            "run_id": run.id if run else None, "status": run.status if run else None,
            "status_label": STATUS_LABELS.get(run.status if run else None, "Not verified"),
            "flags": [{"severity": f.severity, "message": f.message} for f in sorted(flags, key=lambda f: f.severity)],
            "preauth": [{"cdt_code": t.cdt_code, "status": t.status} for t in preauth],
            "patient_portion": portion,
        })
    return out


# --------------------------------------------------------------------------- metrics
def _median(values: list[float]) -> float | None:
    return round(median(values), 1) if values else None


def metrics(db: Session, practice_id: int, weeks: int = 8, today: date | None = None) -> dict:
    today = today or today_local()
    since = datetime.combine(today - timedelta(weeks=weeks), time.min, tzinfo=timezone.utc)
    runs = db.scalars(select(VerificationRun).where(
        VerificationRun.practice_id == practice_id, VerificationRun.queued_at >= since,
        VerificationRun.status != "superseded")).all()
    run_ids = [r.id for r in runs]
    per_week: Counter = Counter()
    end_to_end, human = [], []
    for r in runs:
        if r.approved_at:
            monday = (r.approved_at.date() - timedelta(days=r.approved_at.weekday())).isoformat()
            per_week[monday] += 1
            end_to_end.append((r.approved_at - r.queued_at).total_seconds() / 3600)
            human.append(r.review_seconds / 60)
    exception_ids = set(db.scalars(select(Flag.run_id).where(
        Flag.run_id.in_(run_ids or [0]), Flag.severity.in_(("block", "warn")))).all())
    exception_ids |= set(db.scalars(select(GapFillTask.run_id).where(GapFillTask.run_id.in_(run_ids or [0]))).all())
    evaluated = [r for r in runs if r.status in ("needs_review", "ready_to_approve", "approved")]

    plans = {p.payer_id: p.payer_name for p in db.scalars(select(InsurancePlan).where(InsurancePlan.practice_id == practice_id))}
    missing = db.execute(
        select(FieldSource.payer_id, FieldSource.field_path, func.count())
        .where(FieldSource.run_id.in_(run_ids or [0]), FieldSource.required.is_(True), FieldSource.in_271.is_(False))
        .group_by(FieldSource.payer_id, FieldSource.field_path)
        .order_by(func.count().desc()).limit(15)).all()
    weeks_sorted = sorted(per_week.items())
    return {
        "weeks": weeks,
        "verifications_per_week": [{"week_of": w, "count": c} for w, c in weeks_sorted],
        "total_runs": len(runs), "approved": sum(1 for r in runs if r.approved_at),
        "median_end_to_end_hours": _median(end_to_end),
        "median_human_minutes": _median(human),
        "exception_rate": round(len([r for r in evaluated if r.id in exception_ids]) / len(evaluated), 3) if evaluated else None,
        "top_missing_fields": [{"payer_id": pid, "payer_name": plans.get(pid, pid), "field": path,
                                "label": field_label(path), "count": n} for pid, path, n in missing],
    }


def payer_scorecard(db: Session, practice_id: int, weeks: int = 8, today: date | None = None) -> list[dict]:
    today = today or today_local()
    since = datetime.combine(today - timedelta(weeks=weeks), time.min, tzinfo=timezone.utc)
    rows = db.execute(
        select(VerificationRun, InsurancePlan)
        .join(PatientCoverage, PatientCoverage.id == VerificationRun.coverage_id)
        .join(InsurancePlan, InsurancePlan.id == PatientCoverage.plan_id)
        .where(VerificationRun.practice_id == practice_id, VerificationRun.queued_at >= since,
               VerificationRun.status != "superseded")).all()
    by_payer: dict[str, dict] = {}
    run_payer: dict[int, str] = {}
    for run, plan in rows:
        entry = by_payer.setdefault(plan.payer_id, {"payer_id": plan.payer_id, "payer_name": plan.payer_name,
                                                    "runs": [], "review": []})
        entry["runs"].append(run.id)
        run_payer[run.id] = plan.payer_id
        if run.approved_at:
            entry["review"].append(run.review_seconds / 60)
    run_ids = list(run_payer) or [0]
    fields = db.scalars(select(FieldSource).where(FieldSource.run_id.in_(run_ids), FieldSource.required.is_(True))).all()
    gap_runs = set(db.scalars(select(GapFillTask.run_id).where(GapFillTask.run_id.in_(run_ids))).all())
    responses = db.scalars(select(RawResponse).where(RawResponse.run_id.in_(run_ids))).all()

    out = []
    for payer_id, entry in by_payer.items():
        mine = [f for f in fields if f.payer_id == payer_id and f.run_id in run_payer]
        total = len(mine)
        supplied = Counter(SOURCE_LABELS.get(f.origin, f.origin) if f.origin else "Unknown" for f in mine)
        payer_responses = [r for r in responses if run_payer.get(r.run_id) == payer_id]
        errors = [r for r in payer_responses if r.outcome != "ok"]
        out.append({
            "payer_id": payer_id, "payer_name": entry["payer_name"], "runs": len(entry["runs"]),
            "pct_fields_from_271": round(100 * sum(1 for f in mine if f.in_271) / total, 1) if total else None,
            "pct_runs_needing_gap_fill": round(100 * len([r for r in entry["runs"] if r in gap_runs]) / len(entry["runs"]), 1),
            "supplied_by": [{"source": s, "count": c, "pct": round(100 * c / total, 1)} for s, c in supplied.most_common()],
            "median_review_minutes": _median(entry["review"]),
            "error_rate": round(100 * len(errors) / len(payer_responses), 1) if payer_responses else None,
        })
    return sorted(out, key=lambda r: r["payer_name"])
