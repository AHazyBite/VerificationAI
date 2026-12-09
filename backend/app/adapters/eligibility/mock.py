"""MockEligibility: synthetic 271 responses in Stedi's JSON shape.

Five static fixtures (active, inactive, partial, payer_error, timeout) live in
app/fixtures/eligibility. Other seeded patients get a response built from the
seed world, shaped by the payer's profile (how much that payer's 271 returns).
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from app import seed_data as sd
from app.adapters.eligibility.base import EligibilityRequest, RawEligibilityResponse
from app.breakdown import SRC_STEDI
from app.cdt import CATEGORY_STC, FREQUENCY_GROUPS

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "eligibility"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURE_DIR / f"{name}.json").read_text())


def _stc(code: str) -> dict:
    return {"system": "STC", "value": code}


def _in() -> dict:
    return {"indicator": "IN_NETWORK"}


def build_response(p: sd.SeedPatient, today: date) -> dict:
    plan = sd.PLANS[p.plan]
    profile = plan.profile
    year_start = date(today.year if today.month >= plan.year_start_month else today.year - 1,
                      plan.year_start_month, 1)
    dates = {"plan": {"start": year_start.isoformat()}, "eligibility": {"start": p.effective}}
    person = {
        "memberId": p.member_id,
        "dates": dates,
        "additionalInformation": {"group": {"number": plan.group_number, "name": plan.group_name}},
    }
    body: dict = {
        "id": f"ec_mock_{p.n:04d}",
        "payerId": plan.payer_id,
        "payer": {"type": "PAYER", "name": {"organization": sd.PAYERS[plan.payer_id]}},
        "subscriber": person if p.subscriber is None else {
            "memberId": p.subscriber_id,
            "additionalInformation": person["additionalInformation"]},
        "errors": [], "warnings": [],
    }
    if p.subscriber is not None:
        body["dependent"] = {"dates": dates, "additionalInformation": person["additionalInformation"]}

    period = "CALENDAR_YEAR" if plan.year_start_month == 1 else "SERVICE_YEAR"
    statuses = [{"status": "ACTIVE_COVERAGE", "service": _stc("35"), "coverageLevel": "INDIVIDUAL",
                 "planCoverageDescription": plan.plan_name}]
    remaining_max = plan.annual_max - p.max_used
    if p.inconsistent:
        remaining_max = plan.annual_max + 400
    limitations = [
        {"amount": f"{plan.annual_max:g}", "coverageLevel": "INDIVIDUAL", "service": _stc("35"),
         "network": _in(), "timePeriod": period, "messages": ["ANNUAL MAXIMUM"]},
        {"amount": f"{remaining_max:g}", "coverageLevel": "INDIVIDUAL", "service": _stc("35"),
         "network": _in(), "timePeriod": "REMAINING", "messages": ["ANNUAL MAXIMUM"]},
    ]
    ded_remaining = max(plan.deductible - p.deductible_met, 0)
    deductible = [
        {"amount": f"{plan.deductible:g}", "coverageLevel": "INDIVIDUAL", "service": _stc("35"),
         "network": _in(), "timePeriod": period},
        {"amount": f"{ded_remaining:g}", "coverageLevel": "INDIVIDUAL", "service": _stc("35"),
         "network": _in(), "timePeriod": "REMAINING"},
        {"amount": f"{plan.family_deductible:g}", "coverageLevel": "FAMILY", "service": _stc("35"),
         "network": _in(), "timePeriod": period},
        # Out-of-network rows come back separately and must not be mixed in.
        {"amount": f"{plan.deductible * 2:g}", "coverageLevel": "INDIVIDUAL", "service": _stc("35"),
         "network": {"indicator": "OUT_OF_NETWORK"}, "timePeriod": period},
    ]
    co_insurance: list[dict] = []
    if profile == "stc35_only":
        co_insurance.append({"percent": "0.2", "coverageLevel": "INDIVIDUAL", "service": _stc("35"), "network": _in()})
    else:
        for cat, pct in plan.coinsurance.items():
            stc = CATEGORY_STC[cat]
            entry = {"percent": f"{(100 - pct) / 100:g}", "coverageLevel": "INDIVIDUAL",
                     "service": _stc(stc), "network": _in()}
            if cat in plan.preauth_categories:
                entry["priorAuthIndicator"] = "REQUIRED"
            elif cat in ("major", "prosthodontics"):
                entry["priorAuthIndicator"] = "NOT_REQUIRED"
            co_insurance.append(entry)
            co_insurance.append({"percent": f"{min((100 - pct) / 100 + 0.2, 1):g}", "coverageLevel": "INDIVIDUAL",
                                 "service": _stc(stc), "network": {"indicator": "OUT_OF_NETWORK"}})
            # Category-level deductible rows tell us where the deductible applies.
            deductible.append({"amount": f"{plan.deductible if cat in plan.deductible_applies_to else 0:g}",
                               "coverageLevel": "INDIVIDUAL", "service": _stc(stc),
                               "network": _in(), "timePeriod": period})
        if plan.ortho_lifetime_max is not None:
            co_insurance.append({"percent": "0.5", "coverageLevel": "INDIVIDUAL", "service": _stc("38"),
                                 "network": _in(), "priorAuthIndicator": "REQUIRED",
                                 "serviceLimits": [{"ageMaximum": plan.ortho_age_limit}]})
            limitations.append({"amount": f"{plan.ortho_lifetime_max:g}", "coverageLevel": "INDIVIDUAL",
                                "service": _stc("38"), "network": _in(), "timePeriod": "LIFETIME"})
            limitations.append({"amount": f"{plan.ortho_lifetime_max - p.ortho_used:g}", "coverageLevel": "INDIVIDUAL",
                                "service": _stc("38"), "network": _in(), "timePeriod": "REMAINING"})

    if profile == "full":
        for group, rule in plan.frequency.items():
            codes = sorted(FREQUENCY_GROUPS[group])
            code = next((c for c in codes if c in p.last_service or any(c == pc for pc, _ in p.codes)), codes[0])
            limit: dict = {"delivery": {"quantity": {"qualifier": "VISITS", "value": str(rule["count"])}}}
            if rule["period"] == "months":
                limit["delivery"]["period"] = {"qualifier": "MONTH", "value": str(rule["months"])}
            else:
                limit["delivery"]["period"] = {"qualifier": "CALENDAR_YEAR", "value": "1"}
            if rule.get("age_max"):
                limit["ageMaximum"] = rule["age_max"]
            entry = {"coverageLevel": "INDIVIDUAL", "service": {"system": "CDT", "value": code},
                     "network": _in(), "serviceLimits": [limit]}
            if code in p.last_service:
                entry["dates"] = {"latestVisit": {"start": (today - timedelta(days=p.last_service[code])).isoformat()}}
            limitations.append(entry)

    benefits: dict = {"statuses": statuses, "coInsurance": co_insurance,
                      "deductible": deductible, "limitations": limitations}
    if p.secondary_plan:
        other = sd.PLANS[p.secondary_plan]
        benefits["benefitDescription"] = [{
            "service": _stc("35"),
            "relatedEntities": [{"type": "SECONDARY_PAYER",
                                 "name": {"organization": sd.PAYERS[other.payer_id]}}],
        }]
    body["plans"] = [{"name": plan.plan_name, "benefits": benefits}]
    return body


class MockEligibility:
    source_name = SRC_STEDI  # stands in for the primary electronic source

    def __init__(self, today: date | None = None):
        self._today = today

    def check_eligibility(self, request: EligibilityRequest) -> RawEligibilityResponse:
        from app.core.timeutil import today_local
        today = self._today or today_local()
        patient = sd.patient_by_member_id(request.member_id)
        if patient is None:
            body = load_fixture("payer_error")
            body["errors"][0].update({"code": "75", "description": "Subscriber/Insured Not Found",
                                      "followupAction": "Please Correct and Resubmit"})
            return RawEligibilityResponse(self.source_name, "payer_error", body, http_status=200, error_codes=["75"])
        if patient.fixture == "timeout":
            return RawEligibilityResponse(self.source_name, "timeout", None, http_status=None)
        if patient.fixture == "payer_error":
            body = load_fixture("payer_error")
            return RawEligibilityResponse(self.source_name, "payer_error", body, http_status=200,
                                          error_codes=[e["code"] for e in body["errors"]])
        if patient.fixture in ("inactive", "partial"):
            body = load_fixture(patient.fixture)
            return RawEligibilityResponse(self.source_name, "ok", body, http_status=200)
        return RawEligibilityResponse(self.source_name, "ok", build_response(patient, today), http_status=200)
