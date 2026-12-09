"""Pull the upcoming schedule (and what hangs off it) from the PMS into Postgres."""
from __future__ import annotations

import logging
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.logging import log_event
from app.models import (
    Appointment, Claim, ClaimProcedure, Denial, FeeSchedule, InsurancePlan, Patient,
    PatientCoverage, Payer, TreatmentPlannedProcedure,
)

logger = logging.getLogger("sync")


def _one(db: Session, model, **where):
    return db.scalars(select(model).filter_by(**where)).first()


def upsert_patient(db: Session, practice_id: int, pms_patient_id: str, first: str, last: str, dob: str | None) -> Patient:
    patient = _one(db, Patient, practice_id=practice_id, pms_patient_id=pms_patient_id)
    if patient is None:
        patient = Patient(practice_id=practice_id, pms_patient_id=pms_patient_id)
        db.add(patient)
    patient.first_name, patient.last_name = first, last
    if dob and patient.dob != dob:
        patient.dob = dob
    db.flush()
    return patient


def sync_patient_details(db: Session, practice_id: int, pms, patient: Patient) -> None:
    """Coverage, plan, fee schedule and treatment plan for one patient."""
    for cov in pms.get_patient_coverage(patient.pms_patient_id):
        if cov.payer_id and _one(db, Payer, practice_id=practice_id, payer_id=cov.payer_id) is None:
            db.add(Payer(practice_id=practice_id, payer_id=cov.payer_id, name=cov.payer_name, extra_stcs=[]))
        plan = _one(db, InsurancePlan, practice_id=practice_id, pms_plan_id=cov.pms_plan_id)
        if plan is None:
            plan = InsurancePlan(practice_id=practice_id, pms_plan_id=cov.pms_plan_id)
            db.add(plan)
        plan.payer_id, plan.payer_name = cov.payer_id, cov.payer_name
        plan.group_number, plan.group_name, plan.plan_name = cov.group_number, cov.group_name, cov.plan_name
        plan.benefit_year_start_month = cov.benefit_year_start_month or 1
        if cov.pms_fee_schedule_id:
            sched = _one(db, FeeSchedule, practice_id=practice_id, pms_fee_schedule_id=cov.pms_fee_schedule_id)
            if sched is None:
                fetched = pms.get_fee_schedule(cov.pms_plan_id)
                if fetched is not None:
                    sched = FeeSchedule(practice_id=practice_id, pms_fee_schedule_id=fetched.pms_fee_schedule_id,
                                        name=fetched.name, fees=fetched.fees)
                    db.add(sched)
                    db.flush()
            if sched is not None:
                plan.fee_schedule_id = sched.id
        db.flush()

        row = _one(db, PatientCoverage, practice_id=practice_id, pms_patplan_id=cov.pms_patplan_id)
        if row is None:
            row = PatientCoverage(practice_id=practice_id, pms_patplan_id=cov.pms_patplan_id,
                                  patient_id=patient.id, plan_id=plan.id)
            db.add(row)
        row.plan_id, row.ordinal = plan.id, cov.ordinal
        row.relationship_to_subscriber = cov.relationship
        for attr in ("member_id", "subscriber_id", "subscriber_dob"):
            new = getattr(cov, attr)
            if getattr(row, attr) != new:      # avoid re-encrypting unchanged values
                setattr(row, attr, new)
        row.subscriber_first_name, row.subscriber_last_name = cov.subscriber_first_name, cov.subscriber_last_name
        row.effective_date, row.termination_date = cov.effective_date, cov.termination_date

    seen = set()
    for proc in pms.get_treatment_planned_procedures(patient.pms_patient_id):
        seen.add(proc.pms_proc_id)
        row = _one(db, TreatmentPlannedProcedure, practice_id=practice_id, pms_proc_id=proc.pms_proc_id)
        if row is None:
            row = TreatmentPlannedProcedure(practice_id=practice_id, pms_proc_id=proc.pms_proc_id, patient_id=patient.id)
            db.add(row)
        row.cdt_code, row.tooth, row.fee = proc.cdt_code, proc.tooth, proc.fee
        row.date_planned, row.is_scheduled = proc.date_planned, proc.is_scheduled
    for stale in db.scalars(select(TreatmentPlannedProcedure).where(
            TreatmentPlannedProcedure.patient_id == patient.id)).all():
        if stale.pms_proc_id not in seen:
            db.delete(stale)           # completed or removed in the PMS
    db.flush()


def sync_schedule(db: Session, practice_id: int, pms, start: date, end: date) -> list[int]:
    """Returns the local appointment IDs in the window."""
    ids = []
    for apt in pms.list_upcoming_appointments(start, end):
        patient = upsert_patient(db, practice_id, apt.pms_patient_id, apt.patient_first_name,
                                 apt.patient_last_name, apt.patient_dob)
        sync_patient_details(db, practice_id, pms, patient)
        row = _one(db, Appointment, practice_id=practice_id, pms_appointment_id=apt.pms_appointment_id)
        if row is None:
            row = Appointment(practice_id=practice_id, pms_appointment_id=apt.pms_appointment_id, patient_id=patient.id)
            db.add(row)
        row.patient_id, row.starts_at, row.provider = patient.id, apt.starts_at, apt.provider
        row.status, row.is_new_patient = apt.status, apt.is_new_patient
        row.procedures = [p for p in apt.procedures if p.get("code")]
        db.flush()
        ids.append(row.id)
    log_event(logger, "schedule_synced", appointments=len(ids))
    return ids


def sync_all_patients(db: Session, practice_id: int, pms) -> int:
    """Mock/seed only: load patients who have no upcoming appointment too
    (needed for the year-end list)."""
    count = 0
    for sp in getattr(pms, "list_all_patients", lambda: [])():
        patient = upsert_patient(db, practice_id, sp.pms_patient_id, sp.first, sp.last, sp.dob)
        sync_patient_details(db, practice_id, pms, patient)
        count += 1
    return count


def sync_claims(db: Session, practice_id: int, pms, start: date, end: date) -> int:
    """Roadmap tables. Phase 1 fills them from MockPMS only."""
    count = 0
    for c in pms.get_claims(start, end):
        if _one(db, Claim, practice_id=practice_id, pms_claim_id=c["pms_claim_id"]):
            continue
        patient = _one(db, Patient, practice_id=practice_id, pms_patient_id=c["pms_patient_id"])
        if patient is None:
            continue
        plan = _one(db, InsurancePlan, practice_id=practice_id, pms_plan_id=c.get("pms_plan_id") or "")
        claim = Claim(practice_id=practice_id, pms_claim_id=c["pms_claim_id"], patient_id=patient.id,
                      plan_id=plan.id if plan else None, payer_id=c.get("payer_id") or (plan.payer_id if plan else ""),
                      status=c["status"], date_of_service=c["date_of_service"], date_sent=c.get("date_sent"),
                      date_received=c.get("date_received"), claim_fee=c.get("claim_fee", 0),
                      insurance_paid=c.get("insurance_paid", 0))
        db.add(claim)
        db.flush()
        first_proc = None
        for p in c.get("procedures", []):
            proc = ClaimProcedure(practice_id=practice_id, claim_id=claim.id, cdt_code=p["cdt_code"],
                                  tooth=p.get("tooth"), fee=p.get("fee", 0),
                                  insurance_paid=p.get("insurance_paid", 0), status=p.get("status", "pending"))
            db.add(proc)
            db.flush()
            first_proc = first_proc or proc
        if c.get("denial"):
            d = c["denial"]
            db.add(Denial(practice_id=practice_id, claim_id=claim.id,
                          claim_procedure_id=first_proc.id if first_proc else None, payer_id=claim.payer_id,
                          reason_code=d.get("reason_code"), reason_text=d.get("reason_text"),
                          category=d.get("category"), denied_on=d.get("denied_on")))
        count += 1
    db.flush()
    return count
