"""Normalizer: one fixture per scenario."""
from datetime import date

import pytest

from app import seed_data as sd
from app.adapters.eligibility.base import EligibilityRequest
from app.adapters.eligibility.mock import MockEligibility, build_response, load_fixture
from app.breakdown import SRC_STEDI
from app.services.normalizer import normalize

TODAY = date(2026, 12, 9)


def seed_patient(last: str) -> sd.SeedPatient:
    return next(p for p in sd.PATIENTS if p.last == last)


def built(last: str):
    return normalize(build_response(seed_patient(last), TODAY), SRC_STEDI)


def test_active_fixture_core_fields():
    bd = normalize(load_fixture("active"), SRC_STEDI)
    assert bd.get("eligibility.status") == "active"
    assert bd.get("eligibility.effective_date") == "2023-01-01"
    assert bd.get("eligibility.group_number") == "10010"
    assert bd.get("eligibility.plan_name") == "Delta Dental PPO Plus Premier"
    assert bd.get("eligibility.payer_name") == "Delta Dental of Virginia"
    assert bd.get("eligibility.relationship") == "subscriber"
    assert bd.fields["eligibility.status"].source == SRC_STEDI


def test_coinsurance_percent_is_patient_share():
    """A 0.2 co-insurance row means the patient pays 20%, so the plan pays 80%."""
    bd = normalize(load_fixture("active"), SRC_STEDI)
    assert bd.get("coinsurance.basic") == 80
    assert bd.get("coinsurance.diagnostic") == 100
    assert bd.get("coinsurance.major") == 50


def test_time_period_separates_annual_from_remaining():
    bd = normalize(load_fixture("active"), SRC_STEDI)
    assert bd.get("annual_max.amount") == 1500
    assert bd.get("annual_max.remaining") == 1180
    assert bd.get("annual_max.used") == 320
    assert bd.get("deductible.individual.amount") == 50
    assert bd.get("deductible.individual.remaining") == 20
    assert bd.get("deductible.individual.met") == 30
    assert bd.get("deductible.family.amount") == 150
    assert bd.get("benefit_period.type") == "calendar_year"


def test_out_of_network_rows_are_never_used():
    bd = normalize(load_fixture("active"), SRC_STEDI)
    # OON deductible is 100 and OON basic co-insurance is 0.4; neither may leak in.
    assert bd.get("deductible.individual.amount") == 50
    assert bd.get("coinsurance.basic") == 80
    # The only D0150 row is out-of-network, so no exam frequency or history comes from it.
    assert not bd.has("last_service.D0150")
    assert not bd.has("frequency.exam")


def test_procedure_level_detail_from_cdt_rows():
    bd = normalize(load_fixture("active"), SRC_STEDI)
    assert bd.get("frequency.prophy") == {"count": 1, "period": "months", "months": 6}
    assert bd.get("last_service.D1110") == "2026-06-02"
    assert bd.get("frequency.fluoride") == {"count": 2, "period": "calendar_year", "age_max": 18}


def test_deductible_applies_to_and_preauth():
    bd = normalize(load_fixture("active"), SRC_STEDI)
    assert bd.get("deductible.applies_to") == ["basic"]
    assert bd.get("preauth.categories") == ["major"]


def test_inactive_fixture():
    bd = normalize(load_fixture("inactive"), SRC_STEDI)
    assert bd.get("eligibility.status") == "inactive"
    assert bd.get("eligibility.termination_date") == "2026-10-31"
    assert not bd.has("annual_max.amount")


def test_partial_fixture_leaves_gaps_unknown():
    bd = normalize(load_fixture("partial"), SRC_STEDI)
    assert bd.get("eligibility.status") == "active"
    assert bd.get("annual_max.amount") == 1500
    assert bd.get("eligibility.plan_name") == "Guardian DentalGuard Preferred"  # from planCoverageDescription
    # Nothing is invented: no remaining amounts and no category percentages.
    assert not bd.has("annual_max.remaining")
    assert not bd.has("deductible.individual.remaining")
    assert not any(p.startswith("coinsurance.") for p in bd.fields)
    assert not bd.has("preauth.categories")


def _request(last: str) -> EligibilityRequest:
    p = seed_patient(last)
    return EligibilityRequest(run_id=1, payer_id=sd.PLANS[p.plan].payer_id, member_id=p.member_id,
                              subscriber_first_name=p.first, subscriber_last_name=p.last,
                              subscriber_dob=p.dob, date_of_service=TODAY)


def test_payer_error_fixture():
    resp = MockEligibility(today=TODAY).check_eligibility(_request("Nakagawa"))
    assert resp.outcome == "payer_error" and not resp.usable
    assert resp.error_codes == ["42"]
    assert resp.body["errors"][0]["location"] == "PAYER"  # stored verbatim


def test_timeout_fixture():
    resp = MockEligibility(today=TODAY).check_eligibility(_request("Dlamini"))
    assert resp.outcome == "timeout" and resp.body is None and not resp.usable


def test_unknown_member_is_a_payer_error():
    req = _request("Dlamini")
    req.member_id = "NOPE"
    assert MockEligibility(today=TODAY).check_eligibility(req).error_codes == ["75"]


def test_dependent_uses_dependent_dates():
    bd = built("Echeverria")
    assert bd.get("eligibility.relationship") == "dependent"
    assert bd.get("eligibility.effective_date") == "2023-01-01"


def test_ortho_lifetime_and_age_limit():
    bd = built("Echeverria")
    assert bd.get("ortho.lifetime_max") == 1500
    assert bd.get("ortho.remaining") == 1500
    assert bd.get("ortho.age_limit") == 19
    assert bd.get("coinsurance.ortho") == 50
    assert "ortho" in bd.get("preauth.categories")
    assert bd.get("annual_max.amount") == 1500  # ortho rows must not overwrite the annual max


def test_secondary_payer_sets_cob():
    assert built("Wetherell").get("cob.other_coverage") in (True, None)
    rosalind = normalize(build_response(next(p for p in sd.PATIENTS if p.first == "Rosalind"), TODAY), SRC_STEDI)
    assert rosalind.get("cob.other_coverage") is True


def test_plan_year_benefit_period():
    bd = built("Solbakken")
    assert bd.get("benefit_period.type") == "plan_year"
    assert bd.get("benefit_period.start_month") == 7


def test_stc35_only_profile_has_no_category_percentages():
    plan = sd.PLANS["GUARDIAN-A"]
    patient = sd.SeedPatient(99, "Test", "Person", "1980-01-01", plan.key, 7, [("D2392", "19")])
    bd = normalize(build_response(patient, TODAY), SRC_STEDI)
    assert not any(p.startswith("coinsurance.") for p in bd.fields)


def test_no_frequency_profile():
    bd = built("Vanterpool")
    assert not any(p.startswith("frequency.") for p in bd.fields)
    assert bd.get("coinsurance.preventive") == 100


def test_inconsistent_payer_data_is_passed_through_not_fixed():
    bd = built("Underhill-Nwosu")
    assert bd.get("annual_max.remaining") > bd.get("annual_max.amount")
    assert not bd.has("annual_max.used")


def test_empty_or_odd_bodies_do_not_crash():
    for body in ({}, {"plans": None}, {"plans": [{}]}, {"plans": [{"benefits": {"coInsurance": [{"percent": "abc"}]}}]}):
        normalize(body, SRC_STEDI)


@pytest.mark.parametrize("percent,expected", [("0", 100), ("0.2", 80), ("0.5", 50), ("1", 0), ("0.15", 85)])
def test_percent_inversion_table(percent, expected):
    body = {"plans": [{"benefits": {"coInsurance": [
        {"percent": percent, "service": {"system": "STC", "value": "25"}, "network": {"indicator": "IN_NETWORK"}}]}}]}
    assert normalize(body, SRC_STEDI).get("coinsurance.basic") == expected
