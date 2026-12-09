"""Read models shared by the API and the PDF."""
from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.breakdown import CATEGORIES, BenefitBreakdown, field_label, is_plan_level
from app.cdt import FREQUENCY_GROUPS, cdt_name
from app.core.timeutil import local_date, local_dt
from app.models import (
    BenefitBreakdown as BreakdownRow, Estimate, Flag, GapFillTask, PatientCoverage, PreauthTask,
    SourceSnippet, VerificationRun,
)
from app.rules.engine import latest_service_in_group, next_eligible_date, values_differ
from app.services.estimates import DISCLAIMER
from app.services.verification import default_checked

MONEY_FIELDS = ("annual_max.", "deductible.individual.", "deductible.family.", "ortho.lifetime_max",
                "ortho.used", "ortho.remaining")
SEVERITY_ORDER = {"block": 0, "warn": 1, "info": 2}

SOURCE_LABELS = {
    "edi_271:stedi": "271 (Stedi)", "edi_271:opendental": "271 (Open Dental stored)",
    "plan_cache": "Plan cache", "manual": "Manual entry",
    "document_extraction:trellis": "Trellis paste", "document_extraction:portal": "Portal paste",
    "document_extraction:pdf": "Uploaded PDF",
}


def display_value(path: str, value) -> str:
    if value is None:
        return "Unknown"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if path.startswith("frequency.") and isinstance(value, dict):
        period = {"calendar_year": "calendar year", "benefit_year": "benefit year", "lifetime": "lifetime"}.get(
            value.get("period"), f"{value.get('months')} months")
        text = f"{value.get('count')} per {period}"
        if value.get("age_max") is not None:
            text += f", through age {value['age_max']}"
        return text
    if isinstance(value, list):
        return ", ".join(str(v).replace("_", " ") for v in value) if value else "None"
    if path.startswith("coinsurance."):
        return f"{value:g}%"
    if path.startswith("waiting_period."):
        return "None" if not value else f"{value} months"
    if path.startswith(MONEY_FIELDS) and isinstance(value, (int, float)):
        return f"${value:,.2f}"
    if path == "benefit_period.start_month":
        return date(2000, int(value), 1).strftime("%B")
    return str(value).replace("_", " ")


def _row(bd: BenefitBreakdown, path: str, required: set[str]) -> dict:
    fv = bd.fields.get(path)
    return {
        "path": path, "label": field_label(path),
        "value": fv.value if fv else None,
        "display": display_value(path, fv.value if fv else None),
        "unknown": fv is None,
        "source": fv.source if fv else None,
        "source_label": SOURCE_LABELS.get(fv.source, fv.source) if fv else None,
        "origin": fv.origin if fv else None,
        "origin_label": SOURCE_LABELS.get(fv.origin, fv.origin) if fv and fv.origin else None,
        "confidence": fv.confidence if fv else None,
        "as_of": fv.as_of if fv else None,
        "snippet_id": fv.snippet_id if fv else None,
        "required": path in required,
    }


def breakdown_sections(bd: BenefitBreakdown, required: list[str], appointment_date: date | None) -> list[dict]:
    req = set(required)
    present = set(bd.fields)

    def rows(paths):
        return [_row(bd, p, req) for p in paths]

    def having(prefix: str) -> list[str]:
        return sorted(p for p in present | req if p.startswith(prefix))

    sections = [
        {"title": "Eligibility", "rows": rows([
            "eligibility.status", "eligibility.effective_date", "eligibility.termination_date",
            "eligibility.payer_name", "eligibility.plan_name", "eligibility.group_name",
            "eligibility.group_number", "eligibility.relationship", "eligibility.network_status"])},
        {"title": "Maximum and deductible", "rows": rows([
            "benefit_period.type", "benefit_period.start_month",
            "annual_max.amount", "annual_max.used", "annual_max.remaining",
            "deductible.individual.amount", "deductible.individual.met", "deductible.individual.remaining",
            "deductible.family.amount", "deductible.family.met", "deductible.applies_to"])},
        {"title": "Plan pays by category", "rows": rows(
            [f"coinsurance.{c}" for c in CATEGORIES if c != "ortho" or f"coinsurance.{c}" in present | req])},
    ]
    freq_rows = []
    start_month = int(bd.get("benefit_period.start_month") or 1)
    for path in having("frequency."):
        row = _row(bd, path, req)
        group = path.split(".", 1)[1]
        if group in FREQUENCY_GROUPS:
            last = latest_service_in_group(bd, group)
            if last:
                row["last_service"] = {"code": last[0], "date": last[1].isoformat()}
                rule = bd.get(path)
                if isinstance(rule, dict):
                    eligible = next_eligible_date(rule, last[1], start_month)
                    row["next_eligible"] = eligible.isoformat() if eligible else None
        freq_rows.append(row)
    sections.append({"title": "Frequency limits and history", "rows": freq_rows})
    sections.append({"title": "Waiting periods", "rows": rows(having("waiting_period."))})
    sections.append({"title": "Clauses and pre-authorization", "rows": rows(
        ["missing_tooth_clause", "downgrade.posterior_composite", "downgrade.porcelain_crown_molar",
         "preauth.categories"] + (["preauth.codes"] if "preauth.codes" in present else []))})
    if having("ortho."):
        sections.append({"title": "Orthodontics", "rows": rows(
            ["ortho.lifetime_max", "ortho.used", "ortho.remaining", "ortho.age_limit"])})
    sections.append({"title": "Other", "rows": rows(["cob.other_coverage"] + (["notes"] if "notes" in present else []))})
    return [s for s in sections if s["rows"]]


def diff_rows(bd: BenefitBreakdown, pms_current: dict) -> list[dict]:
    """Open Dental current value | new value | source | confidence, per writable field."""
    checked = set(default_checked(bd, pms_current))
    paths = sorted({p for p in bd.fields if is_plan_level(p)} | {p for p in pms_current if is_plan_level(p)})
    out = []
    for path in paths:
        fv = bd.fields.get(path)
        current = pms_current.get(path)
        out.append({
            "path": path, "label": field_label(path),
            "pms_value": current, "pms_display": display_value(path, current) if path in pms_current else "Not entered",
            "new_value": fv.value if fv else None,
            "new_display": display_value(path, fv.value) if fv else "Unknown",
            "source": fv.source if fv else None,
            "source_label": SOURCE_LABELS.get(fv.source, fv.source) if fv else None,
            "confidence": fv.confidence if fv else None,
            "differs": fv is not None and (path not in pms_current or values_differ(fv.value, current)),
            "writable": fv is not None,
            "default_checked": path in checked,
        })
    return out


def run_summary(db: Session, run: VerificationRun) -> dict:
    patient, appointment, cov = run.patient, run.appointment, run.coverage
    flags = db.scalars(select(Flag).where(Flag.run_id == run.id)).all()
    flags = sorted(flags, key=lambda f: SEVERITY_ORDER.get(f.severity, 9))
    gap = db.scalars(select(GapFillTask).where(GapFillTask.run_id == run.id, GapFillTask.status == "open")).first()
    estimate = db.scalars(select(Estimate).where(Estimate.run_id == run.id)).first()
    codes = [p["code"] for p in (appointment.procedures if appointment else [])]
    preauth_open = db.scalars(select(PreauthTask).where(
        PreauthTask.patient_id == patient.id, PreauthTask.status.in_(("needed", "sent")))).all()
    return {
        "run_id": run.id, "status": run.status, "kind": run.kind,
        "patient_id": patient.id, "patient_name": f"{patient.last_name}, {patient.first_name}",
        "appointment_id": appointment.id if appointment else None,
        "appointment_at": local_dt(appointment.starts_at).isoformat() if appointment else None,
        "provider": appointment.provider if appointment else None,
        "codes": codes,
        "payer_name": cov.plan.payer_name, "group_number": cov.plan.group_number,
        "flags": [{"code": f.code, "severity": f.severity, "message": f.message, "cdt_code": f.cdt_code} for f in flags],
        "worst_severity": flags[0].severity if flags else None,
        "gap_fill": {"task_id": gap.id, "missing": [{"path": p, "label": field_label(p)} for p in gap.missing_fields]} if gap else None,
        "open_preauth": [{"id": t.id, "cdt_code": t.cdt_code, "status": t.status} for t in preauth_open],
        "patient_portion": float(estimate.patient_total) if estimate and estimate.patient_total is not None else None,
        "estimate_complete": bool(estimate and estimate.complete),
        "queued_at": run.queued_at.isoformat() if run.queued_at else None,
        "approved_at": run.approved_at.isoformat() if run.approved_at else None,
    }


def run_detail(db: Session, run: VerificationRun) -> dict:
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).first()
    summary = run_summary(db, run)
    if row is None:
        return {**summary, "sections": [], "diff": [], "estimate": None, "preauth": [], "coverages": []}
    bd = BenefitBreakdown.from_json(row.data)
    appointment = run.appointment
    estimate = db.scalars(select(Estimate).where(Estimate.run_id == run.id)).first()
    preauth = db.scalars(select(PreauthTask).where(PreauthTask.patient_id == run.patient_id)
                         .order_by(PreauthTask.id.desc())).all()
    coverages = db.scalars(select(PatientCoverage).where(PatientCoverage.patient_id == run.patient_id)
                           .order_by(PatientCoverage.ordinal)).all()
    return {
        **summary,
        "procedures": [{**p, "description": cdt_name(p["code"])} for p in (appointment.procedures if appointment else [])],
        "sections": breakdown_sections(bd, row.required_fields or [], local_date(appointment.starts_at) if appointment else None),
        "diff": diff_rows(bd, row.pms_current or {}),
        "eligibility_outcome": row.data.get("outcome"),
        "estimate": {
            "lines": estimate.lines, "complete": estimate.complete,
            "total_fee": float(estimate.total_fee) if estimate.total_fee is not None else None,
            "insurance_total": float(estimate.insurance_total) if estimate.insurance_total is not None else None,
            "patient_total": float(estimate.patient_total) if estimate.patient_total is not None else None,
            "disclaimer": DISCLAIMER,
        } if estimate else None,
        "preauth": [preauth_json(t) for t in preauth],
        "coverages": [{"ordinal": c.ordinal, "payer_name": c.plan.payer_name, "group_number": c.plan.group_number,
                       "relationship": c.relationship_to_subscriber} for c in coverages],
        "written_fields": run.written_fields,
        "has_pdf": bool(run.pdf_path),
    }


def preauth_json(t: PreauthTask) -> dict:
    return {"id": t.id, "patient_id": t.patient_id,
            "patient_name": f"{t.patient.last_name}, {t.patient.first_name}",
            "cdt_code": t.cdt_code, "description": cdt_name(t.cdt_code), "tooth": t.tooth, "status": t.status,
            "owner_id": t.owner_id, "created_at": t.created_at.isoformat() if t.created_at else None,
            "sent_on": t.sent_on.isoformat() if t.sent_on else None,
            "decided_on": t.decided_on.isoformat() if t.decided_on else None,
            "expires_on": t.expires_on.isoformat() if t.expires_on else None,
            "notes": t.notes, "run_id": t.run_id}


def snippet_text(db: Session, snippet_id: int) -> str | None:
    snippet = db.get(SourceSnippet, snippet_id)
    return snippet.text if snippet else None
