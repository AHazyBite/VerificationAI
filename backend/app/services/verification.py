"""The verification waterfall and everything that changes a run.

Per patient:
  1. plan cache          plan-level benefits by payer + group
  2. 271                 patient-specific values, primary source then fallback
  3. field coverage      required fields for the scheduled CDT codes
  4. gap-fill task       only for missing required fields
  5. Unknown             anything still missing. Never invented.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.adapters.eligibility.base import PRIMARY_STC, EligibilityRequest, RawEligibilityResponse
from app.adapters.eligibility.stedi import is_retryable
from app.adapters.pms.base import BenefitChange, PmsWritesDisabled
from app.breakdown import (
    ALL_PLAN_LEVEL_FIELDS, SRC_CACHE, SRC_DOC_PREFIX, SRC_MANUAL, BenefitBreakdown, FieldValue, is_plan_level,
)
from app.cdt import category_for, required_fields_for
from app.core import audit
from app.core.config import Settings
from app.core.logging import log_event
from app.core.timeutil import local_date, today_local
from app.models import (
    Appointment, BenefitBreakdown as BreakdownRow, Estimate, FeeSchedule, FieldSource, Flag,
    GapFillTask, InsurancePlan, Patient, PatientCoverage, Payer, PmsWrite, Practice, PreauthTask,
    RawResponse, SourceSnippet, UploadedDocument, VerificationRun,
)
from app.rules.engine import PRE_ESTIMATE_RULES, RuleContext, rule_max_vs_estimate
from app.services import plan_cache
from app.services.estimates import estimate_visit
from app.services.normalizer import normalize
from app.services.redactor import KnownIdentity, redact

logger = logging.getLogger("verification")

OPEN_STATUSES = ("queued", "running", "needs_review", "ready_to_approve", "error")
OPEN_PREAUTH = ("needed", "sent")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def effective_setting(db: Session, practice_id: int, settings: Settings, key: str):
    """practices.settings overrides the environment default."""
    practice = db.get(Practice, practice_id)
    override = (practice.settings or {}).get(key) if practice else None
    return getattr(settings, key) if override is None else override


# --------------------------------------------------------------------------- runs
def create_run(db: Session, practice_id: int, patient_id: int, coverage_id: int,
               appointment_id: int | None, kind: str) -> VerificationRun:
    """Create a run and retire any unapproved run it replaces."""
    older = db.scalars(select(VerificationRun).where(
        VerificationRun.patient_id == patient_id, VerificationRun.coverage_id == coverage_id,
        VerificationRun.appointment_id == appointment_id,
        VerificationRun.status.in_(OPEN_STATUSES))).all()
    for old in older:
        old.status = "superseded"
        for task in db.scalars(select(GapFillTask).where(GapFillTask.run_id == old.id, GapFillTask.status == "open")):
            task.status, task.closed_at = "dismissed", _now()
    run = VerificationRun(practice_id=practice_id, patient_id=patient_id, coverage_id=coverage_id,
                          appointment_id=appointment_id, kind=kind, status="queued")
    db.add(run)
    db.flush()
    return run


def primary_coverage(db: Session, patient_id: int) -> PatientCoverage | None:
    return db.scalars(select(PatientCoverage).where(PatientCoverage.patient_id == patient_id)
                      .order_by(PatientCoverage.ordinal)).first()


def _build_request(db: Session, run: VerificationRun, on_date: date) -> EligibilityRequest:
    cov, patient = run.coverage, run.patient
    payer = db.scalars(select(Payer).where(Payer.practice_id == run.practice_id,
                                           Payer.payer_id == cov.plan.payer_id)).first()
    stcs = [PRIMARY_STC] + [s for s in (payer.extra_stcs if payer else []) if s != PRIMARY_STC]
    shares_subscriber_id = (cov.relationship_to_subscriber != "self"
                            and (not cov.member_id or cov.member_id == cov.subscriber_id))
    if shares_subscriber_id:
        # Dependent without a unique member ID: send subscriber + dependent.
        return EligibilityRequest(
            run_id=run.id, payer_id=cov.plan.payer_id, member_id=cov.subscriber_id or "",
            subscriber_first_name=cov.subscriber_first_name or "", subscriber_last_name=cov.subscriber_last_name or "",
            subscriber_dob=cov.subscriber_dob, date_of_service=on_date, service_type_codes=stcs,
            dependent_first_name=patient.first_name, dependent_last_name=patient.last_name,
            dependent_dob=patient.dob, pms_patient_id=patient.pms_patient_id)
    return EligibilityRequest(
        run_id=run.id, payer_id=cov.plan.payer_id, member_id=cov.member_id or cov.subscriber_id or "",
        subscriber_first_name=patient.first_name, subscriber_last_name=patient.last_name,
        subscriber_dob=patient.dob, date_of_service=on_date, service_type_codes=stcs,
        pms_patient_id=patient.pms_patient_id)


def execute_run(db: Session, run: VerificationRun, pms, sources: list, settings: Settings,
                today: date | None = None, final_attempt: bool = True) -> str:
    """Run the waterfall. Returns the run status, or "retry" when the payer
    was temporarily unavailable and the job should try again later."""
    today = today or today_local()
    cov = run.coverage
    plan: InsurancePlan = cov.plan
    appointment = run.appointment
    appt_date = local_date(appointment.starts_at) if appointment else today
    refresh = run.kind == "refresh"
    run.status = "running"
    run.error_code = None

    bd = BenefitBreakdown()
    if refresh:
        previous = db.scalars(
            select(BreakdownRow).join(VerificationRun, VerificationRun.id == BreakdownRow.run_id)
            .where(VerificationRun.coverage_id == cov.id, BreakdownRow.run_id != run.id)
            .order_by(BreakdownRow.id.desc())).first()
        if previous is not None:
            for path, fv in BenefitBreakdown.from_json(previous.data).fields.items():
                if is_plan_level(path):
                    bd.fields[path] = fv

    # 1. plan cache
    entry = plan_cache.get_valid_entry(db, run.practice_id, plan.payer_id, plan.group_number,
                                       plan.benefit_year_start_month, today)
    bd.merge(plan_cache.cached_fields(entry), overwrite=not refresh)

    # 2. 271: primary source, then fallback
    request = _build_request(db, run, appt_date)
    fresh: BenefitBreakdown | None = None
    first: RawEligibilityResponse | None = None
    for source in sources:
        try:
            response = source.check_eligibility(request)
        except Exception as exc:  # adapter bug or network fault: never fatal for the run
            log_event(logger, "eligibility_source_failed", level=logging.WARNING, run_id=run.id,
                      source=getattr(source, "source_name", "unknown"), error=type(exc).__name__)
            response = RawEligibilityResponse(getattr(source, "source_name", "unknown"), "error")
        first = first or response
        db.add(RawResponse(practice_id=run.practice_id, run_id=run.id, source=response.source,
                           payer_id=plan.payer_id, outcome=response.outcome, http_status=response.http_status,
                           body=response.body, raw_text=response.raw_text))
        log_event(logger, "eligibility_response", run_id=run.id, source=response.source, outcome=response.outcome)
        if response.usable:
            fresh = normalize(response.body, response.source)
            first = response
            break
    outcome = first.outcome if first else "error"
    if fresh is None and first is not None and not final_attempt and is_retryable(first):
        run.status = "queued"
        return "retry"

    in_271: list[str] = []
    if fresh is not None:
        in_271 = sorted(fresh.fields)
        for path, fv in fresh.fields.items():
            if refresh and is_plan_level(path) and bd.has(path):
                continue  # refresh touches patient-specific fields only
            bd.fields[path] = fv
        plan_cache.store_fields(db, run.practice_id, plan.payer_id, plan.group_number,
                                plan.benefit_year_start_month, fresh.fields,
                                int(effective_setting(db, run.practice_id, settings, "plan_cache_ttl_days")), today)
    run.sources_received_at = _now()

    try:
        pms_current = pms.get_plan_benefits(plan.pms_plan_id)
    except Exception as exc:
        log_event(logger, "pms_benefits_unavailable", level=logging.WARNING, run_id=run.id, error=type(exc).__name__)
        pms_current = {}

    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).first()
    if row is None:
        row = BreakdownRow(practice_id=run.practice_id, run_id=run.id, patient_id=run.patient_id, plan_id=plan.id)
        db.add(row)
    data = bd.to_json()
    data["in_271"] = in_271
    data["outcome"] = outcome
    row.data, row.pms_current = data, pms_current
    db.flush()
    evaluate_run(db, run, today)
    return run.status


# --------------------------------------------------------------------------- evaluation
def _age_on(dob: str | None, on: date) -> int | None:
    try:
        born = date.fromisoformat(dob) if dob else None
    except ValueError:
        return None
    if born is None:
        return None
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def plan_fees(db: Session, plan: InsurancePlan) -> dict[str, float]:
    sched = db.get(FeeSchedule, plan.fee_schedule_id) if plan.fee_schedule_id else None
    return dict(sched.fees) if sched else {}


def evaluate_run(db: Session, run: VerificationRun, today: date | None = None) -> None:
    """Recompute required fields, flags, estimate, tasks and status from the
    stored breakdown. Called after the waterfall and after every edit."""
    today = today or today_local()
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).one()
    bd = BenefitBreakdown.from_json(row.data)
    in_271 = set(row.data.get("in_271", []))
    cov, patient, appointment = run.coverage, run.patient, run.appointment
    plan = cov.plan
    procedures = list(appointment.procedures) if appointment else []
    appt_date = local_date(appointment.starts_at) if appointment else today

    inactive = bd.get("eligibility.status") == "inactive"
    required = ["eligibility.status"] if inactive else required_fields_for(procedures)
    missing = [f for f in required if not bd.has(f)]
    row.required_fields = required

    approved_codes = set(db.scalars(select(PreauthTask.cdt_code).where(
        PreauthTask.patient_id == patient.id, PreauthTask.status == "approved")).all())
    coverage_count = len(db.scalars(select(PatientCoverage.id).where(PatientCoverage.patient_id == patient.id)).all())
    ctx = RuleContext(
        breakdown=bd, procedures=procedures, appointment_date=appt_date, pms_current=row.pms_current or {},
        has_secondary_on_file=coverage_count > 1, patient_age=_age_on(patient.dob, appt_date),
        eligibility_outcome=row.data.get("outcome", "ok"), approved_preauth_codes=approved_codes)
    flags = [f for rule in PRE_ESTIMATE_RULES for f in rule(ctx)]

    not_covered: dict[str, str] = {}
    for f in flags:
        if f.code == "frequency_exceeded" and f.cdt_code:
            group_codes = [p["code"] for p in procedures if p["code"] == f.cdt_code]
            for code in group_codes:
                not_covered[code] = "Frequency limit: not payable on this date"
        if f.code == "waiting_period" and f.data.get("ends"):
            for p in procedures:
                if category_for(p["code"]) == f.data.get("category"):
                    not_covered[p["code"]] = "Waiting period: not payable on this date"
    est = estimate_visit(procedures, bd, plan_fees(db, plan), not_covered)
    ctx.estimated_insurance = est.uncapped_insurance
    flags.extend(rule_max_vs_estimate(ctx))

    db.execute(delete(Flag).where(Flag.run_id == run.id))
    for f in flags:
        db.add(Flag(practice_id=run.practice_id, run_id=run.id, code=f.code, severity=f.severity,
                    cdt_code=f.cdt_code, message=f.message, data=f.data))

    estimate = db.scalars(select(Estimate).where(Estimate.run_id == run.id)).first()
    if estimate is None:
        estimate = Estimate(practice_id=run.practice_id, run_id=run.id, appointment_id=run.appointment_id)
        db.add(estimate)
    estimate.lines, estimate.total_fee = est.lines_json(), est.total_fee
    estimate.insurance_total, estimate.patient_total, estimate.complete = est.insurance_total, est.patient_total, est.complete

    # pre-authorization tasks
    for f in flags:
        if f.code != "preauth_required":
            continue
        tooth = next((p.get("tooth") for p in procedures if p["code"] == f.cdt_code), None)
        exists = db.scalars(select(PreauthTask).where(
            PreauthTask.patient_id == patient.id, PreauthTask.cdt_code == f.cdt_code,
            PreauthTask.status.in_(OPEN_PREAUTH))).first()
        if exists is None:
            db.add(PreauthTask(practice_id=run.practice_id, patient_id=patient.id, run_id=run.id,
                               appointment_id=run.appointment_id, cdt_code=f.cdt_code, tooth=tooth))

    # gap-fill task: only the missing required fields
    tasks = db.scalars(select(GapFillTask).where(GapFillTask.run_id == run.id).order_by(GapFillTask.id)).all()
    open_task = next((t for t in tasks if t.status == "open"), None)
    dismissed = any(t.status == "dismissed" for t in tasks)
    if missing:
        if open_task is not None:
            open_task.missing_fields = missing
        elif not dismissed:
            open_task = GapFillTask(practice_id=run.practice_id, run_id=run.id,
                                    payer_name=plan.payer_name, missing_fields=missing)
            db.add(open_task)
    elif open_task is not None:
        open_task.status, open_task.closed_at, open_task.missing_fields = "done", _now(), []
        open_task = None

    # who supplied each required field (payer scorecard)
    db.execute(delete(FieldSource).where(FieldSource.run_id == run.id))
    for path in required:
        fv = bd.fields.get(path)
        db.add(FieldSource(practice_id=run.practice_id, run_id=run.id, payer_id=plan.payer_id, field_path=path,
                           required=True, in_271=path in in_271, source=fv.source if fv else None,
                           origin=(fv.origin or fv.source) if fv else None,
                           confidence=fv.confidence if fv else None, snippet_id=fv.snippet_id if fv else None))

    row.eligibility_status = bd.get("eligibility.status")
    row.annual_max_remaining = bd.get("annual_max.remaining")
    row.deductible_remaining = bd.get("deductible.individual.remaining")

    if run.status not in ("approved", "superseded"):
        db.flush()
        open_preauth = db.scalars(select(PreauthTask.id).where(
            PreauthTask.patient_id == patient.id, PreauthTask.status.in_(OPEN_PREAUTH),
            PreauthTask.cdt_code.in_([p["code"] for p in procedures] or [""]))).first()
        has_exception = (any(f.severity in ("block", "warn") for f in flags)
                         or (open_task is not None and open_task.status == "open") or open_preauth is not None)
        run.status = "needs_review" if has_exception else "ready_to_approve"
    db.flush()


# --------------------------------------------------------------------------- edits
def _save_breakdown(db: Session, run: VerificationRun, bd: BenefitBreakdown) -> BreakdownRow:
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).one()
    data = dict(row.data)
    data["fields"] = bd.to_json()["fields"]
    row.data = data
    return row


def _load(db: Session, run: VerificationRun) -> BenefitBreakdown:
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).one()
    return BenefitBreakdown.from_json(row.data)


def _cache_and_propagate(db: Session, run: VerificationRun, changed: dict[str, FieldValue], settings: Settings) -> None:
    """Store new plan-level values in the plan cache and fill the same gaps on
    other open runs for the same plan."""
    plan = run.coverage.plan
    if not any(is_plan_level(p) for p in changed):
        return
    plan_cache.store_fields(db, run.practice_id, plan.payer_id, plan.group_number,
                            plan.benefit_year_start_month, changed,
                            int(effective_setting(db, run.practice_id, settings, "plan_cache_ttl_days")))
    siblings = db.scalars(
        select(VerificationRun).join(PatientCoverage, PatientCoverage.id == VerificationRun.coverage_id)
        .where(PatientCoverage.plan_id == plan.id, VerificationRun.id != run.id,
               VerificationRun.status.in_(("needs_review", "ready_to_approve")))).all()
    for other in siblings:
        other_bd = _load(db, other)
        touched = False
        for path, fv in changed.items():
            if is_plan_level(path) and not other_bd.has(path):
                other_bd.fields[path] = FieldValue(value=fv.value, source=SRC_CACHE, origin=fv.origin or fv.source,
                                                   confidence=fv.confidence, as_of=fv.as_of, snippet_id=fv.snippet_id)
                touched = True
        if touched:
            _save_breakdown(db, other, other_bd)
            db.flush()
            evaluate_run(db, other)


def manual_edit(db: Session, run: VerificationRun, path: str, value, user_id: int, settings: Settings) -> None:
    bd = _load(db, run)
    old = bd.get(path)
    if value is None:
        bd.fields.pop(path, None)
    else:
        bd.fields[path] = FieldValue(value=value, source=SRC_MANUAL, confidence=1.0)
    _save_breakdown(db, run, bd)
    audit.record(db, "edit", user_id=user_id, practice_id=run.practice_id, entity_type="verification_run",
                 entity_id=run.id, detail={"field": path, "old": old, "new": value, "source": SRC_MANUAL})
    db.flush()
    evaluate_run(db, run)
    if value is not None:
        _cache_and_propagate(db, run, {path: bd.fields[path]}, settings)


def store_document(db: Session, run: VerificationRun, input_type: str, content: bytes, content_type: str,
                   user_id: int, settings: Settings) -> UploadedDocument:
    """Uploads live under DATA_DIR/uploads, outside the web root, named by record ID."""
    digest = hashlib.sha256(content).hexdigest()
    doc = UploadedDocument(practice_id=run.practice_id, run_id=run.id, input_type=input_type,
                           content_type=content_type, size_bytes=len(content), sha256=digest, uploaded_by=user_id)
    db.add(doc)
    db.flush()
    folder = Path(settings.data_dir) / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"doc-{doc.id}.bin"
    path.write_bytes(content)
    path.chmod(0o600)
    doc.storage_path = str(path)
    return doc


def apply_extraction(db: Session, run: VerificationRun, input_type: str, text: str, document: UploadedDocument,
                     extractor, user_id: int, settings: Settings) -> dict:
    """Gap fill: extract the missing fields from pasted/uploaded content."""
    task = db.scalars(select(GapFillTask).where(GapFillTask.run_id == run.id, GapFillTask.status == "open")).first()
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).one()
    targets = list(task.missing_fields) if task else [f for f in row.required_fields
                                                      if f not in row.data.get("fields", {})]
    if getattr(extractor, "external", False):
        cov, patient = run.coverage, run.patient
        text = redact(text, KnownIdentity(
            names=[patient.first_name, patient.last_name, cov.subscriber_first_name or "", cov.subscriber_last_name or ""],
            dobs=[d for d in (patient.dob, cov.subscriber_dob) if d],
            ids=[i for i in (cov.member_id, cov.subscriber_id) if i]))
    bd = _load(db, run)
    # Ask for the fields this patient is missing, plus any plan-level field we do
    # not have yet: one document then serves everyone on the same plan.
    wanted = targets + [f for f in ALL_PLAN_LEVEL_FIELDS if f not in targets and not bd.has(f)]
    results = extractor.extract(text, wanted)
    source = f"{SRC_DOC_PREFIX}{input_type}"
    changed: dict[str, FieldValue] = {}
    for item in results:
        if bd.has(item.path) and item.path not in targets:
            continue  # never overwrite a value another source already supplied
        snippet = SourceSnippet(practice_id=run.practice_id, document_id=document.id, text=item.snippet[:1000])
        db.add(snippet)
        db.flush()
        fv = FieldValue(value=item.value, source=source, confidence=item.confidence, snippet_id=snippet.id)
        bd.fields[item.path] = fv
        changed[item.path] = fv
    _save_breakdown(db, run, bd)
    filled = sorted(f for f in changed if f in targets)
    audit.record(db, "upload", user_id=user_id, practice_id=run.practice_id, entity_type="uploaded_document",
                 entity_id=document.id, detail={"run_id": run.id, "input_type": input_type,
                                                "fields_filled": filled, "fields_total": len(changed)})
    db.flush()
    evaluate_run(db, run)
    _cache_and_propagate(db, run, changed, settings)
    still_missing = [f for f in targets if f not in changed]
    log_event(logger, "gap_fill_applied", run_id=run.id, filled=len(filled), extra=len(changed) - len(filled),
              still_missing=len(still_missing))
    return {"filled": filled, "also_captured": sorted(f for f in changed if f not in targets),
            "still_missing": still_missing}


def dismiss_gap_task(db: Session, task: GapFillTask, user_id: int) -> None:
    """Accept that the remaining fields stay Unknown."""
    task.status, task.closed_at, task.closed_by = "dismissed", _now(), user_id
    run = db.get(VerificationRun, task.run_id)
    audit.record(db, "edit", user_id=user_id, practice_id=task.practice_id, entity_type="gap_fill_task",
                 entity_id=task.id, detail={"status": "dismissed", "left_unknown": task.missing_fields})
    db.flush()
    evaluate_run(db, run)


# --------------------------------------------------------------------------- approve
class ApprovalBlocked(Exception):
    pass


def writable_fields(bd: BenefitBreakdown) -> list[str]:
    """Fields that map to Open Dental's plan benefits and so can be written."""
    return sorted(p for p in bd.fields if is_plan_level(p))


def default_checked(bd: BenefitBreakdown, pms_current: dict) -> list[str]:
    from app.rules.engine import values_differ
    out = []
    for path in writable_fields(bd):
        fv = bd.fields[path]
        if fv.confidence >= 0.9 and (path not in pms_current or values_differ(fv.value, pms_current[path])):
            out.append(path)
    return out


def approve_run(db: Session, run: VerificationRun, user_id: int, checked_fields: list[str] | None,
                pms, settings: Settings) -> dict:
    """A person approved this run. Generate the PDF, write the checked fields
    to the PMS (only when OD_WRITE_ENABLED), then mark verified."""
    from app.services.pdf import render_breakdown_pdf

    if run.status not in ("needs_review", "ready_to_approve"):
        raise ApprovalBlocked("run is not awaiting approval")
    if db.scalars(select(GapFillTask.id).where(GapFillTask.run_id == run.id, GapFillTask.status == "open")).first():
        raise ApprovalBlocked("finish or dismiss the gap-fill task first")
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).one()
    bd = BenefitBreakdown.from_json(row.data)
    if checked_fields is None:
        checked_fields = default_checked(bd, row.pms_current or {})
    allowed = set(writable_fields(bd))
    checked = [f for f in checked_fields if f in allowed]

    pdf_bytes = render_breakdown_pdf(db, run)
    folder = Path(settings.data_dir) / "pdf"
    folder.mkdir(parents=True, exist_ok=True)
    pdf_path = folder / f"run-{run.id}.pdf"
    pdf_path.write_bytes(pdf_bytes)
    pdf_path.chmod(0o600)
    run.pdf_path = str(pdf_path)

    written = False
    plan, cov = run.coverage.plan, run.coverage
    if settings.od_write_enabled:
        try:
            if checked:
                result = pms.write_benefits(plan.pms_plan_id, [BenefitChange(f, bd.get(f)) for f in checked])
                db.add(PmsWrite(practice_id=run.practice_id, run_id=run.id, kind="write_benefits",
                                pms_ref=plan.pms_plan_id, adapter=pms.name,
                                payload={"changes": {f: bd.get(f) for f in checked}, "result": result}))
            for ref, kind in ((plan.pms_plan_id, "benefits"), (cov.pms_patplan_id, "eligibility")):
                result = pms.mark_verified(ref, kind)
                db.add(PmsWrite(practice_id=run.practice_id, run_id=run.id, kind="mark_verified",
                                pms_ref=ref, adapter=pms.name, payload={"kind": kind, "result": result}))
            written = True
        except PmsWritesDisabled:
            written = False

    run.status, run.approved_at, run.approved_by = "approved", _now(), user_id
    run.written_fields = checked if written else []
    audit.record(db, "approve", user_id=user_id, practice_id=run.practice_id, entity_type="verification_run",
                 entity_id=run.id, detail={"checked_fields": checked, "written_to_pms": written,
                                           "pms_adapter": pms.name})
    db.flush()
    log_event(logger, "run_approved", run_id=run.id, fields=len(checked), written=written)
    return {"run_id": run.id, "checked_fields": checked, "written_to_pms": written}
