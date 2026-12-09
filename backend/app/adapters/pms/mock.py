"""MockPMS: serves the synthetic seed world. Writes are kept in the pms_writes
table so the API process and the worker see the same state."""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

from app import seed_data as sd
from app.adapters.pms.base import (
    BenefitChange, PmsAppointment, PmsCoverage, PmsFeeSchedule, PmsPlannedProcedure,
)


class MockPMS:
    name = "mock"

    def __init__(self, session_factory=None, today: date | None = None):
        self._session_factory = session_factory
        self._today = today

    @property
    def today(self) -> date:
        from app.core.timeutil import today_local
        return self._today or today_local()

    # -- reads -------------------------------------------------------------
    def list_upcoming_appointments(self, start: date, end: date) -> list[PmsAppointment]:
        out = []
        for p in sd.PATIENTS:
            when = sd.appointment_time(p, self.today)
            if when is None or not (start <= when.date() <= end):
                continue
            fees = sd.FEE_SCHEDULES["FS-OFFICE"]["fees"]
            out.append(PmsAppointment(
                pms_appointment_id=f"APT-{2000 + p.n}",
                pms_patient_id=p.pms_patient_id,
                patient_first_name=p.first, patient_last_name=p.last, patient_dob=p.dob,
                starts_at=when, provider="DOC1" if p.n % 2 else "HYG1",
                is_new_patient=p.new_patient,
                procedures=[{"code": c, "tooth": t, "fee": fees.get(c)} for c, t in p.codes],
            ))
        return out

    def list_all_patients(self) -> list[sd.SeedPatient]:
        return list(sd.PATIENTS)

    def _patient(self, patient_id: str) -> sd.SeedPatient | None:
        return next((p for p in sd.PATIENTS if p.pms_patient_id == patient_id), None)

    def get_patient_coverage(self, patient_id: str) -> list[PmsCoverage]:
        p = self._patient(patient_id)
        if p is None:
            return []
        out = [self._coverage(p, p.plan, 1)]
        if p.secondary_plan:
            out.append(self._coverage(p, p.secondary_plan, 2))
        return out

    def _coverage(self, p: sd.SeedPatient, plan_key: str, ordinal: int) -> PmsCoverage:
        plan = sd.PLANS[plan_key]
        sub = p.subscriber
        term = None
        if p.terminated_days_ago is not None and ordinal == 1:
            term = self.today - timedelta(days=p.terminated_days_ago)
        return PmsCoverage(
            pms_patplan_id=f"PP-{p.n}-{ordinal}",
            pms_patient_id=p.pms_patient_id,
            pms_plan_id=plan.pms_plan_id,
            ordinal=ordinal,
            relationship=p.relationship,
            member_id=p.member_id if ordinal == 1 else f"{p.member_id}S",
            subscriber_id=p.subscriber_id,
            subscriber_first_name=sub[0] if sub else p.first,
            subscriber_last_name=sub[1] if sub else p.last,
            subscriber_dob=sub[2] if sub else p.dob,
            effective_date=date.fromisoformat(p.effective),
            termination_date=term,
            payer_id=plan.payer_id, payer_name=sd.PAYERS[plan.payer_id],
            group_number=plan.group_number, group_name=plan.group_name, plan_name=plan.plan_name,
            benefit_year_start_month=plan.year_start_month,
            pms_fee_schedule_id=plan.fee_schedule,
        )

    def _plan(self, plan_id: str) -> sd.SeedPlan | None:
        return next((pl for pl in sd.PLANS.values() if pl.pms_plan_id == plan_id), None)

    def get_plan_benefits(self, plan_id: str) -> dict[str, object]:
        plan = self._plan(plan_id)
        if plan is None:
            return {}
        current = plan.truth_fields()
        # Open Dental rarely has the fine print entered; mimic that.
        for path in list(current):
            if path.startswith(("frequency.", "downgrade.", "preauth.", "waiting_period.")) or path == "missing_tooth_clause":
                del current[path]
        current.update(plan.od_overrides)
        current.update(self._written(plan_id))
        return current

    def _written(self, plan_id: str) -> dict:
        if self._session_factory is None:
            return {}
        from app.models import PmsWrite
        out: dict = {}
        with self._session_factory() as db:
            rows = db.scalars(select(PmsWrite).where(
                PmsWrite.kind == "write_benefits", PmsWrite.pms_ref == plan_id,
                PmsWrite.adapter == "mock").order_by(PmsWrite.id)).all()
            for row in rows:
                out.update(row.payload.get("changes", {}))
        return out

    def get_fee_schedule(self, plan_id: str) -> PmsFeeSchedule | None:
        plan = self._plan(plan_id)
        if plan is None:
            return None
        fs = sd.FEE_SCHEDULES[plan.fee_schedule]
        return PmsFeeSchedule(plan.fee_schedule, fs["name"], dict(fs["fees"]))

    def get_treatment_planned_procedures(self, patient_id: str) -> list[PmsPlannedProcedure]:
        p = self._patient(patient_id)
        if p is None:
            return []
        fees = sd.FEE_SCHEDULES["FS-OFFICE"]["fees"]
        out = []
        for i, (code, tooth) in enumerate(p.tx_planned):
            out.append(PmsPlannedProcedure(f"TP-{p.n}-{i}", p.pms_patient_id, code, tooth,
                                           fees.get(code, 0), self.today - timedelta(days=45 + p.n), False))
        for i, (code, tooth) in enumerate(p.codes):
            out.append(PmsPlannedProcedure(f"SP-{p.n}-{i}", p.pms_patient_id, code, tooth,
                                           fees.get(code, 0), self.today - timedelta(days=20), True))
        return out

    def get_claims(self, start: date, end: date) -> list[dict]:
        return [c for c in sd.claims(self.today) if start <= c["date_of_service"] <= end]

    # -- writes (recorded by the caller in pms_writes) ----------------------
    def write_benefits(self, plan_id: str, changes: list[BenefitChange]) -> dict:
        return {"plan_id": plan_id, "changes": {c.field: c.value for c in changes}}

    def mark_verified(self, patient_plan_id: str, kind: str) -> dict:
        verify_type = "InsuranceBenefit" if kind == "benefits" else "PatientEnrollment"
        return {"VerifyType": verify_type, "FKey": patient_plan_id,
                "DateLastVerified": self.today.isoformat()}
