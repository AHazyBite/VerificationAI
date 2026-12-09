"""Data model.

Single practice today; practice_id stays on tenant-owned tables for later.
Member IDs, subscriber IDs and DOBs use EncryptedStr (AES-GCM). SSNs are never stored.
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer,
    Numeric, String, Text, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.crypto import EncryptedStr
from app.core.db import Base

PK = BigInteger().with_variant(Integer, "sqlite")


def pk() -> Mapped[int]:
    return mapped_column(PK, primary_key=True, autoincrement=True)


def practice_fk() -> Mapped[int]:
    return mapped_column(ForeignKey("practices.id"), index=True)


def created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Practice(Base):
    __tablename__ = "practices"
    id: Mapped[int] = pk()
    name: Mapped[str] = mapped_column(String(200))
    npi: Mapped[str | None] = mapped_column(String(20))
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = created()


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    email: Mapped[str] = mapped_column(String(254), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(20))  # admin | coordinator | front_desk
    password_hash: Mapped[str] = mapped_column(String(255))
    totp_secret: Mapped[str | None] = mapped_column(EncryptedStr)
    totp_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = created()


class UserSession(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = pk()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    mfa_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = created()
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Payer(Base):
    __tablename__ = "payers"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    payer_id: Mapped[str] = mapped_column(String(40))  # electronic payer ID
    name: Mapped[str] = mapped_column(String(200))
    # Extra service type codes this payer is confirmed to accept alongside 35.
    extra_stcs: Mapped[list] = mapped_column(JSONB, default=list)
    __table_args__ = (UniqueConstraint("practice_id", "payer_id"),)


class FeeSchedule(Base):
    __tablename__ = "fee_schedules"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    pms_fee_schedule_id: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(200))
    fees: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"D1110": 98.0}
    __table_args__ = (UniqueConstraint("practice_id", "pms_fee_schedule_id"),)


class InsurancePlan(Base):
    __tablename__ = "insurance_plans"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    pms_plan_id: Mapped[str] = mapped_column(String(40))
    payer_id: Mapped[str] = mapped_column(String(40), index=True)
    payer_name: Mapped[str] = mapped_column(String(200))
    group_number: Mapped[str] = mapped_column(String(80))
    group_name: Mapped[str | None] = mapped_column(String(200))
    plan_name: Mapped[str | None] = mapped_column(String(200))
    benefit_year_start_month: Mapped[int] = mapped_column(Integer, default=1)
    fee_schedule_id: Mapped[int | None] = mapped_column(ForeignKey("fee_schedules.id"))
    __table_args__ = (UniqueConstraint("practice_id", "pms_plan_id"),)


class Patient(Base):
    __tablename__ = "patients"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    pms_patient_id: Mapped[str] = mapped_column(String(40))
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    dob: Mapped[str | None] = mapped_column(EncryptedStr)  # ISO date, encrypted
    __table_args__ = (UniqueConstraint("practice_id", "pms_patient_id"),)


class PatientCoverage(Base):
    __tablename__ = "patient_coverages"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("insurance_plans.id"), index=True)
    pms_patplan_id: Mapped[str] = mapped_column(String(40))
    ordinal: Mapped[int] = mapped_column(Integer, default=1)  # 1 primary, 2 secondary
    relationship_to_subscriber: Mapped[str] = mapped_column(String(20), default="self")
    member_id: Mapped[str | None] = mapped_column(EncryptedStr)
    subscriber_id: Mapped[str | None] = mapped_column(EncryptedStr)
    subscriber_first_name: Mapped[str | None] = mapped_column(String(100))
    subscriber_last_name: Mapped[str | None] = mapped_column(String(100))
    subscriber_dob: Mapped[str | None] = mapped_column(EncryptedStr)
    effective_date: Mapped[date | None] = mapped_column(Date)
    termination_date: Mapped[date | None] = mapped_column(Date)
    __table_args__ = (UniqueConstraint("practice_id", "pms_patplan_id"),)

    patient: Mapped[Patient] = relationship()
    plan: Mapped[InsurancePlan] = relationship()


class Appointment(Base):
    __tablename__ = "appointments"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    pms_appointment_id: Mapped[str] = mapped_column(String(40))
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    provider: Mapped[str | None] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="scheduled")
    is_new_patient: Mapped[bool] = mapped_column(Boolean, default=False)
    # [{"code": "D2740", "tooth": "30", "fee": 1250.0}]
    procedures: Mapped[list] = mapped_column(JSONB, default=list)
    __table_args__ = (UniqueConstraint("practice_id", "pms_appointment_id"),)

    patient: Mapped[Patient] = relationship()


class TreatmentPlannedProcedure(Base):
    __tablename__ = "treatment_planned_procedures"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    pms_proc_id: Mapped[str] = mapped_column(String(40))
    cdt_code: Mapped[str] = mapped_column(String(10))
    tooth: Mapped[str | None] = mapped_column(String(10))
    fee: Mapped[float] = mapped_column(Float, default=0)
    date_planned: Mapped[date | None] = mapped_column(Date)
    is_scheduled: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("practice_id", "pms_proc_id"),)


class VerificationRun(Base):
    __tablename__ = "verification_runs"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    appointment_id: Mapped[int | None] = mapped_column(ForeignKey("appointments.id"), index=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    coverage_id: Mapped[int] = mapped_column(ForeignKey("patient_coverages.id"))
    kind: Mapped[str] = mapped_column(String(20))  # primary | refresh | on_demand | rollover
    # queued | running | needs_review | ready_to_approve | approved | error
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    error_code: Mapped[str | None] = mapped_column(String(60))
    queued_at: Mapped[datetime] = created()
    sources_received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    review_seconds: Mapped[int] = mapped_column(Integer, default=0)
    pdf_path: Mapped[str | None] = mapped_column(String(400))
    written_fields: Mapped[list | None] = mapped_column(JSONB)

    patient: Mapped[Patient] = relationship()
    coverage: Mapped[PatientCoverage] = relationship()
    appointment: Mapped[Appointment | None] = relationship()


class RawResponse(Base):
    """Every eligibility response, stored verbatim. Purged after retention_days."""
    __tablename__ = "raw_responses"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int] = mapped_column(ForeignKey("verification_runs.id"), index=True)
    source: Mapped[str] = mapped_column(String(40))  # edi_271:stedi | edi_271:opendental
    payer_id: Mapped[str] = mapped_column(String(40))
    outcome: Mapped[str] = mapped_column(String(20))  # ok | payer_error | timeout | error
    http_status: Mapped[int | None] = mapped_column(Integer)
    body: Mapped[dict | None] = mapped_column(JSONB)
    raw_text: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = created()
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BenefitBreakdown(Base):
    __tablename__ = "benefit_breakdowns"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int] = mapped_column(ForeignKey("verification_runs.id"), unique=True)
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("insurance_plans.id"), index=True)
    # {"fields": {path: {value, source, origin, confidence, as_of, snippet_id}}}
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Open Dental's values at the time of the run, same field paths.
    pms_current: Mapped[dict] = mapped_column(JSONB, default=dict)
    required_fields: Mapped[list] = mapped_column(JSONB, default=list)
    # Key columns for reporting
    eligibility_status: Mapped[str | None] = mapped_column(String(20), index=True)
    annual_max_remaining: Mapped[float | None] = mapped_column(Numeric(10, 2))
    deductible_remaining: Mapped[float | None] = mapped_column(Numeric(10, 2))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class FieldSource(Base):
    """One row per required field per run: who supplied it. Feeds the scorecard."""
    __tablename__ = "field_sources"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int] = mapped_column(ForeignKey("verification_runs.id"), index=True)
    payer_id: Mapped[str] = mapped_column(String(40), index=True)
    field_path: Mapped[str] = mapped_column(String(120))
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    in_271: Mapped[bool] = mapped_column(Boolean, default=False)
    # edi_271:stedi | edi_271:opendental | plan_cache | document_extraction:* | manual | None
    source: Mapped[str | None] = mapped_column(String(60))
    origin: Mapped[str | None] = mapped_column(String(60))  # original source behind plan_cache
    confidence: Mapped[float | None] = mapped_column(Float)
    snippet_id: Mapped[int | None] = mapped_column(ForeignKey("source_snippets.id"))
    __table_args__ = (UniqueConstraint("run_id", "field_path"),)


class SourceSnippet(Base):
    __tablename__ = "source_snippets"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    document_id: Mapped[int | None] = mapped_column(ForeignKey("uploaded_documents.id"))
    text: Mapped[str] = mapped_column(Text)


class Flag(Base):
    __tablename__ = "flags"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int] = mapped_column(ForeignKey("verification_runs.id"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(10))  # block | warn | info
    cdt_code: Mapped[str | None] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)


class GapFillTask(Base):
    __tablename__ = "gap_fill_tasks"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int] = mapped_column(ForeignKey("verification_runs.id"), index=True)
    payer_name: Mapped[str] = mapped_column(String(200))
    missing_fields: Mapped[list] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | done | dismissed
    created_at: Mapped[datetime] = created()
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


class UploadedDocument(Base):
    """Pasted text or an uploaded file. Content lives on disk outside the web root."""
    __tablename__ = "uploaded_documents"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int | None] = mapped_column(ForeignKey("verification_runs.id"), index=True)
    input_type: Mapped[str] = mapped_column(String(20))  # trellis | portal | pdf
    content_type: Mapped[str] = mapped_column(String(80))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_path: Mapped[str | None] = mapped_column(String(400))
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = created()
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PlanCacheEntry(Base):
    """Plan-level benefits shared by everyone on payer + group."""
    __tablename__ = "plan_cache_entries"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    payer_id: Mapped[str] = mapped_column(String(40))
    group_number: Mapped[str] = mapped_column(String(80))
    fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    cached_at: Mapped[datetime] = created()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    benefit_year_start: Mapped[date] = mapped_column(Date)  # year this entry belongs to
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (Index("ix_plan_cache_lookup", "practice_id", "payer_id", "group_number"),)


class Estimate(Base):
    __tablename__ = "estimates"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int] = mapped_column(ForeignKey("verification_runs.id"), unique=True)
    appointment_id: Mapped[int | None] = mapped_column(ForeignKey("appointments.id"), index=True)
    lines: Mapped[list] = mapped_column(JSONB, default=list)
    total_fee: Mapped[float | None] = mapped_column(Numeric(10, 2))
    insurance_total: Mapped[float | None] = mapped_column(Numeric(10, 2))
    patient_total: Mapped[float | None] = mapped_column(Numeric(10, 2))
    complete: Mapped[bool] = mapped_column(Boolean, default=False)


class PreauthTask(Base):
    __tablename__ = "preauth_tasks"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("verification_runs.id"))
    appointment_id: Mapped[int | None] = mapped_column(ForeignKey("appointments.id"))
    cdt_code: Mapped[str] = mapped_column(String(10))
    tooth: Mapped[str | None] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="needed")  # needed|sent|approved|denied|expired
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = created()
    sent_on: Mapped[date | None] = mapped_column(Date)
    decided_on: Mapped[date | None] = mapped_column(Date)
    expires_on: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)

    patient: Mapped[Patient] = relationship()


class AuditLog(Base):
    """Append-only. The app role has INSERT and SELECT only, a trigger rejects
    UPDATE/DELETE for everyone, and each row carries the previous row's hash."""
    __tablename__ = "audit_log"
    id: Mapped[int] = pk()
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    practice_id: Mapped[int | None] = mapped_column(BigInteger)
    user_id: Mapped[int | None] = mapped_column(BigInteger)
    action: Mapped[str] = mapped_column(String(40), index=True)
    entity_type: Mapped[str | None] = mapped_column(String(40))
    entity_id: Mapped[int | None] = mapped_column(BigInteger)
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    row_hash: Mapped[str] = mapped_column(String(64))


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = pk()
    kind: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued|running|done|failed
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    dedupe_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(120))  # exception class only
    created_at: Mapped[datetime] = created()
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PmsWrite(Base):
    """Record of every write sent to the PMS (and MockPMS's stored state)."""
    __tablename__ = "pms_writes"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    run_id: Mapped[int | None] = mapped_column(ForeignKey("verification_runs.id"))
    kind: Mapped[str] = mapped_column(String(30))  # write_benefits | mark_verified
    pms_ref: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    adapter: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = created()


# --- Roadmap tables (Phases 5-9). Populated only from MockPMS in Phase 1. ---

class Claim(Base):
    __tablename__ = "claims"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    pms_claim_id: Mapped[str] = mapped_column(String(40))
    patient_id: Mapped[int] = mapped_column(ForeignKey("patients.id"), index=True)
    plan_id: Mapped[int | None] = mapped_column(ForeignKey("insurance_plans.id"))
    payer_id: Mapped[str] = mapped_column(String(40), index=True)
    claim_type: Mapped[str] = mapped_column(String(10), default="P")
    status: Mapped[str] = mapped_column(String(20))  # unsent|sent|received|denied|paid
    date_of_service: Mapped[date | None] = mapped_column(Date)
    date_sent: Mapped[date | None] = mapped_column(Date)
    date_received: Mapped[date | None] = mapped_column(Date)
    claim_fee: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    insurance_paid: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    write_off: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    __table_args__ = (UniqueConstraint("practice_id", "pms_claim_id"),)


class ClaimProcedure(Base):
    __tablename__ = "claim_procedures"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    cdt_code: Mapped[str] = mapped_column(String(10))
    tooth: Mapped[str | None] = mapped_column(String(10))
    fee: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    insurance_paid: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    status: Mapped[str] = mapped_column(String(20), default="pending")


class Denial(Base):
    __tablename__ = "denials"
    id: Mapped[int] = pk()
    practice_id: Mapped[int] = practice_fk()
    claim_id: Mapped[int] = mapped_column(ForeignKey("claims.id"), index=True)
    claim_procedure_id: Mapped[int | None] = mapped_column(ForeignKey("claim_procedures.id"))
    payer_id: Mapped[str] = mapped_column(String(40), index=True)
    reason_code: Mapped[str | None] = mapped_column(String(20))
    reason_text: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(40))  # frequency|waiting_period|...
    denied_on: Mapped[date | None] = mapped_column(Date)
    appeal_status: Mapped[str] = mapped_column(String(20), default="none")
