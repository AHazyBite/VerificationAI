"""Eligibility source interface.

Every source returns a RawEligibilityResponse whose `body` uses Stedi's
real-time eligibility JSON shape (plans[].benefits...). The X12 271 parser
produces the same shape, so one normalizer handles every source.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Protocol

# Dental Care first; the category codes are added only for payers confirmed
# to accept several service type codes in one request (payers.extra_stcs).
PRIMARY_STC = "35"
CATEGORY_STCS = ["23", "41", "25", "26", "24", "36", "39", "40", "38"]


@dataclass
class EligibilityRequest:
    run_id: int
    payer_id: str
    member_id: str
    subscriber_first_name: str
    subscriber_last_name: str
    subscriber_dob: str | None
    date_of_service: date
    service_type_codes: list[str] = field(default_factory=lambda: [PRIMARY_STC])
    cdt_codes: list[str] = field(default_factory=list)
    # Only set when the patient is a dependent without their own member ID.
    dependent_first_name: str | None = None
    dependent_last_name: str | None = None
    dependent_dob: str | None = None
    # Lets OpenDentalStoredEligibility find the patient's stored 271s.
    pms_patient_id: str | None = None


@dataclass
class RawEligibilityResponse:
    source: str                      # edi_271:stedi | edi_271:opendental
    outcome: str                     # ok | payer_error | timeout | error
    body: dict | None = None         # verbatim JSON (Stedi shape)
    raw_text: str | None = None      # verbatim X12, when the source is X12
    http_status: int | None = None
    error_codes: list[str] = field(default_factory=list)
    received_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def usable(self) -> bool:
        return self.outcome == "ok" and self.body is not None


class EligibilitySource(Protocol):
    source_name: str

    def check_eligibility(self, request: EligibilityRequest) -> RawEligibilityResponse: ...
