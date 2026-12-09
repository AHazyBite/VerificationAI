"""DentalXChangeEligibility: stub only.

The office uses DentalXChange ClaimConnect inside Open Dental. Those 271s are
read back through OpenDentalStoredEligibility; there is no direct integration.
A direct DentalXChange API would be a new paid service: ask before building.
"""
from __future__ import annotations

from app.adapters.eligibility.base import EligibilityRequest, RawEligibilityResponse


class DentalXChangeEligibility:
    source_name = "edi_271:dentalxchange"

    def check_eligibility(self, request: EligibilityRequest) -> RawEligibilityResponse:
        raise NotImplementedError("DentalXChange direct eligibility is not built (stub)")
