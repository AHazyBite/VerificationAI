"""PMS adapter interface. Open Dental is reached only through its official API."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


@dataclass
class PmsAppointment:
    pms_appointment_id: str
    pms_patient_id: str
    patient_first_name: str
    patient_last_name: str
    patient_dob: str | None
    starts_at: datetime
    provider: str | None = None
    status: str = "scheduled"
    is_new_patient: bool = False
    procedures: list[dict] = field(default_factory=list)  # {code, tooth, fee}


@dataclass
class PmsCoverage:
    pms_patplan_id: str
    pms_patient_id: str
    pms_plan_id: str
    ordinal: int
    relationship: str               # self | spouse | child | other
    member_id: str | None
    subscriber_id: str | None
    subscriber_first_name: str | None
    subscriber_last_name: str | None
    subscriber_dob: str | None
    effective_date: date | None
    termination_date: date | None
    # plan
    payer_id: str
    payer_name: str
    group_number: str
    group_name: str | None
    plan_name: str | None
    benefit_year_start_month: int
    pms_fee_schedule_id: str | None


@dataclass
class PmsFeeSchedule:
    pms_fee_schedule_id: str
    name: str
    fees: dict[str, float]


@dataclass
class PmsPlannedProcedure:
    pms_proc_id: str
    pms_patient_id: str
    cdt_code: str
    tooth: str | None
    fee: float
    date_planned: date | None
    is_scheduled: bool


@dataclass
class BenefitChange:
    field: str      # canonical field path
    value: object


class PmsWritesDisabled(RuntimeError):
    """Raised when a write is attempted while OD_WRITE_ENABLED is false."""


class PMSAdapter(Protocol):
    name: str

    def list_upcoming_appointments(self, start: date, end: date) -> list[PmsAppointment]: ...
    def get_patient_coverage(self, patient_id: str) -> list[PmsCoverage]: ...
    def get_plan_benefits(self, plan_id: str) -> dict[str, object]:
        """Benefits the PMS currently holds, as canonical field paths."""
    def get_fee_schedule(self, plan_id: str) -> PmsFeeSchedule | None: ...
    def get_treatment_planned_procedures(self, patient_id: str) -> list[PmsPlannedProcedure]: ...
    def get_claims(self, start: date, end: date) -> list[dict]: ...
    def write_benefits(self, plan_id: str, changes: list[BenefitChange]) -> dict: ...
    def mark_verified(self, patient_plan_id: str, kind: str) -> dict:
        """kind: 'benefits' (InsuranceBenefit, keyed by plan) or
        'eligibility' (PatientEnrollment, keyed by patient plan)."""
