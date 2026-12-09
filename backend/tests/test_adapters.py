"""Stedi, Open Dental API, stored-271 and CSV adapters (no network: mock transports)."""
import json
import os
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

from app.adapters.eligibility.base import CATEGORY_STCS, EligibilityRequest
from app.adapters.eligibility.mock import load_fixture
from app.adapters.eligibility.stedi import StediEligibility, build_request_body, is_retryable
from app.adapters.pms.base import BenefitChange, PmsWritesDisabled
from app.adapters.pms.csv_import import CsvImportPMS
from app.adapters.pms.opendental import OpenDentalApiPMS, benefits_to_canonical
from app.breakdown import SRC_STEDI
from app.services.normalizer import normalize


def request(**kw) -> EligibilityRequest:
    base = dict(run_id=42, payer_id="62308", member_id="U3141592653", subscriber_first_name="Jaguar",
                subscriber_last_name="Dent", subscriber_dob="1996-05-05", date_of_service=date(2026, 12, 17))
    base.update(kw)
    return EligibilityRequest(**base)


# --------------------------------------------------------------------------- Stedi
def test_request_body_matches_stedi_json_shape():
    body = build_request_body(request(), "1999999984", "One")
    assert body == {
        "payerId": "62308",
        "provider": {"name": {"organization": "One"}, "npi": "1999999984"},
        "subscriber": {"memberId": "U3141592653", "name": {"person": {"firstName": "Jaguar", "lastName": "Dent"}},
                       "dateOfBirth": "1996-05-05"},
        "encounter": {"services": [{"value": "35", "system": "STC"}], "dates": {"service": {"start": "2026-12-17"}}},
        "externalPatientId": "run-42",
    }


def test_service_type_35_first_then_supported_category_codes():
    body = build_request_body(request(service_type_codes=["35"] + CATEGORY_STCS), "1", "One")
    assert [s["value"] for s in body["encounter"]["services"]] == ["35", "23", "41", "25", "26", "24", "36", "39", "40", "38"]


def test_dependent_is_sent_only_when_given():
    body = build_request_body(request(dependent_first_name="Jordan", dependent_last_name="Doe", dependent_dob="2001-07-14"), "1", "One")
    assert body["dependent"] == {"name": {"person": {"firstName": "Jordan", "lastName": "Doe"}}, "dateOfBirth": "2001-07-14"}
    assert "dependent" not in build_request_body(request(), "1", "One")


def stedi(handler) -> StediEligibility:
    return StediEligibility("test_key", "https://healthcare.us.stedi.com/2026-06-01", "1999999984", "One",
                            transport=httpx.MockTransport(handler))


def test_stedi_success_is_stored_verbatim():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["auth"], seen["body"] = str(req.url), req.headers["authorization"], json.loads(req.content)
        return httpx.Response(200, json=load_fixture("active"))

    resp = stedi(handler).check_eligibility(request())
    assert seen["url"] == "https://healthcare.us.stedi.com/2026-06-01/eligibility-check"
    assert seen["auth"] == "Key test_key" and seen["body"]["payerId"] == "62308"
    assert resp.outcome == "ok" and resp.body == load_fixture("active") and resp.source == SRC_STEDI


def test_stedi_payer_error_in_a_200_response():
    resp = stedi(lambda r: httpx.Response(200, json=load_fixture("payer_error"))).check_eligibility(request())
    assert resp.outcome == "payer_error" and resp.error_codes == ["42"] and is_retryable(resp)


def test_stedi_correctable_errors_are_not_retried():
    body = {"errors": [{"code": "72", "followupAction": "Please Correct and Resubmit", "location": "SUBSCRIBER"}]}
    resp = stedi(lambda r: httpx.Response(200, json=body)).check_eligibility(request())
    assert resp.outcome == "payer_error" and not is_retryable(resp)
    body42 = {"errors": [{"code": "42", "followupAction": "Please Correct and Resubmit"}]}
    assert not is_retryable(stedi(lambda r: httpx.Response(200, json=body42)).check_eligibility(request()))


def test_stedi_timeout_and_bad_responses():
    def timeout(req):
        raise httpx.ReadTimeout("slow", request=req)

    assert stedi(timeout).check_eligibility(request()).outcome == "timeout"
    assert is_retryable(stedi(timeout).check_eligibility(request()))
    assert stedi(lambda r: httpx.Response(502, text="<html>bad gateway</html>")).check_eligibility(request()).outcome == "error"
    assert stedi(lambda r: httpx.Response(401, json={"message": "Unauthorized"})).check_eligibility(request()).outcome == "payer_error"


STEDI_DENTAL_MOCKS = [
    ("AMTAS00425", "Falcon", "Dent", "007007007", "1985-06-07"),
    ("84103", "Aardvark", "Dent", "AFK987654321", "1970-12-12"),
    ("62308", "Jaguar", "Dent", "U3141592653", "1996-05-05"),
    ("10134", "Elephant", "Dent", "88877788", "1984-02-29"),
    ("52133", "Beaver", "Dent", "404404404", "1969-06-28"),
]


@pytest.mark.skipif(not os.environ.get("STEDI_API_KEY"), reason="STEDI_API_KEY not set (use a Stedi test-mode key)")
@pytest.mark.parametrize("payer_id,first,last,member_id,dob", STEDI_DENTAL_MOCKS)
def test_stedi_mock_dental_requests(payer_id, first, last, member_id, dob):
    """Integration: Stedi's published mock dental requests, test-mode key only."""
    source = StediEligibility(os.environ["STEDI_API_KEY"], "https://healthcare.us.stedi.com/2026-06-01", "1999999984", "One")
    resp = source.check_eligibility(request(payer_id=payer_id, subscriber_first_name=first, subscriber_last_name=last,
                                            member_id=member_id, subscriber_dob=dob, date_of_service=date.today()))
    assert resp.outcome == "ok", resp.error_codes
    bd = normalize(resp.body, SRC_STEDI)
    assert bd.get("eligibility.status") in ("active", "inactive")
    for path, value in bd.with_prefix("coinsurance.").items():
        assert 0 <= value <= 100


# --------------------------------------------------------------------------- Open Dental API
OD = {
    "/api/v1/appointments": [{"AptNum": 11, "PatNum": 7, "AptDateTime": "2026-12-17 09:00:00", "provAbbr": "DOC1", "IsNewPatient": "false"}],
    "/api/v1/patients/7": {"PatNum": 7, "FName": "Synthetic", "LName": "Person", "Birthdate": "1980-02-03"},
    "/api/v1/procedurelogs": [{"ProcNum": 5, "PatNum": 7, "procCode": "D2740", "ToothNum": "30", "ProcFee": "1350.00", "DateTP": "2026-11-01", "AptNum": 11}],
    "/api/v1/patplans": [{"PatPlanNum": 3, "PatNum": 7, "InsSubNum": 4, "Ordinal": 1, "Relationship": "Self", "PatID": ""}],
    "/api/v1/inssubs/4": {"InsSubNum": 4, "PlanNum": 9, "Subscriber": 7, "SubscriberID": "SYN1", "DateEffective": "2023-01-01", "DateTerm": "0001-01-01"},
    "/api/v1/insplans/9": {"PlanNum": 9, "CarrierNum": 2, "GroupNum": "10010", "GroupName": "Synthetic Group", "MonthRenew": 1, "FeeSched": 55},
    "/api/v1/carriers/2": {"CarrierNum": 2, "CarrierName": "Delta Dental of Virginia", "ElectID": "54084"},
    "/api/v1/covcats": [{"CovCatNum": 1, "EbenefitCat": "Diagnostic"}, {"CovCatNum": 3, "EbenefitCat": "Restorative"},
                        {"CovCatNum": 6, "EbenefitCat": "Crowns"}, {"CovCatNum": 0, "EbenefitCat": "None"}],
    "/api/v1/benefits": [
        {"BenefitNum": 1, "PlanNum": 9, "CovCatNum": 3, "BenefitType": "CoInsurance", "Percent": 80, "MonetaryAmt": "-1", "CoverageLevel": "None", "TimePeriod": "CalendarYear"},
        {"BenefitNum": 2, "PlanNum": 9, "CovCatNum": 0, "BenefitType": "Deductible", "Percent": -1, "MonetaryAmt": "50", "CoverageLevel": "Individual", "TimePeriod": "CalendarYear"},
        {"BenefitNum": 3, "PlanNum": 9, "CovCatNum": 0, "BenefitType": "Limitations", "Percent": -1, "MonetaryAmt": "1500", "CoverageLevel": "Individual", "TimePeriod": "CalendarYear"},
        {"BenefitNum": 4, "PlanNum": 9, "CovCatNum": 6, "BenefitType": "WaitingPeriod", "Percent": -1, "MonetaryAmt": "-1", "CoverageLevel": "None", "QuantityQualifier": "Months", "Quantity": 12},
        {"BenefitNum": 5, "PlanNum": 9, "CovCatNum": 0, "CodeNum": 44, "BenefitType": "Limitations", "Percent": -1, "MonetaryAmt": "-1", "CoverageLevel": "None", "Quantity": 2},
    ],
    "/api/v1/insverifies": {"InsVerifyNum": 1},
}


def od_adapter(write_enabled=False, log=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if log is not None:
            log.append((req.method, req.url.path, json.loads(req.content) if req.content else None, req.headers["authorization"]))
        if req.method != "GET":
            return httpx.Response(200, json={})
        return httpx.Response(200, json=OD.get(req.url.path, []))

    return OpenDentalApiPMS("http://10.0.0.5:30223/api/v1", "DEV", "CUST", write_enabled=write_enabled,
                            transport=httpx.MockTransport(handler))


def test_opendental_reads_map_to_the_interface():
    log = []
    pms = od_adapter(log=log)
    appt = pms.list_upcoming_appointments(date(2026, 12, 16), date(2026, 12, 19))[0]
    assert (appt.pms_appointment_id, appt.pms_patient_id, appt.patient_dob) == ("11", "7", "1980-02-03")
    assert appt.procedures == [{"code": "D2740", "tooth": "30", "fee": 1350.0}]
    cov = pms.get_patient_coverage("7")[0]
    assert (cov.payer_id, cov.group_number, cov.member_id, cov.relationship) == ("54084", "10010", "SYN1", "self")
    assert cov.effective_date == date(2023, 1, 1) and cov.termination_date is None
    assert log[0][3] == "ODFHIR DEV/CUST"
    assert pms.get_treatment_planned_procedures("7")[0].cdt_code == "D2740"


def test_opendental_benefits_to_canonical():
    assert od_adapter().get_plan_benefits("9") == {
        "coinsurance.basic": 80, "deductible.individual.amount": 50.0, "annual_max.amount": 1500.0,
        "benefit_period.type": "calendar_year", "waiting_period.major": 12}
    assert benefits_to_canonical([], {}) == {}


def test_opendental_writes_are_disabled_behind_the_flag():
    log = []
    pms = od_adapter(write_enabled=False, log=log)
    with pytest.raises(PmsWritesDisabled):
        pms.write_benefits("9", [BenefitChange("coinsurance.basic", 70)])
    with pytest.raises(PmsWritesDisabled):
        pms.mark_verified("9", "benefits")
    assert not [entry for entry in log if entry[0] != "GET"]


def test_opendental_write_and_insverifies_when_enabled():
    log = []
    pms = od_adapter(write_enabled=True, log=log)
    result = pms.write_benefits("9", [BenefitChange("coinsurance.basic", 70), BenefitChange("coinsurance.major", 50),
                                      BenefitChange("frequency.prophy", {"count": 1})])
    assert result == {"written": ["coinsurance.basic", "coinsurance.major"], "skipped": ["frequency.prophy"]}
    writes = [(m, p, b) for m, p, b, _ in log if m != "GET"]
    assert writes[0][:2] == ("PUT", "/api/v1/benefits/1") and writes[0][2]["Percent"] == 70       # existing row updated
    assert writes[1][:2] == ("POST", "/api/v1/benefits") and writes[1][2]["CovCatNum"] == 6      # new row created
    log.clear()
    pms.mark_verified("9", "benefits")
    pms.mark_verified("3", "eligibility")
    puts = [(p, b) for m, p, b, _ in log if m == "PUT"]
    assert puts[0][0] == "/api/v1/insverifies" and puts[0][1]["VerifyType"] == "InsuranceBenefit" and puts[0][1]["FKey"] == 9
    assert puts[1][1]["VerifyType"] == "PatientEnrollment" and puts[1][1]["FKey"] == 3


def test_stored_271_is_read_through_etrans_and_parsed():
    from app.adapters.eligibility.opendental_stored import OpenDentalStoredEligibility
    from tests.test_x12_271 import ACTIVE

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/etranss"):
            assert req.url.params["PatNum"] == "7"
            return httpx.Response(200, json=[
                {"EtransNum": 1, "Etype": "ERA_835", "DateTimeTrans": now, "EtransMessageTextNum": 100},
                {"EtransNum": 2, "Etype": "BenefitResponse", "DateTimeTrans": now, "EtransMessageTextNum": 200},
                {"EtransNum": 3, "Etype": "BenefitResponse", "DateTimeTrans": "2020-01-01 00:00:00", "EtransMessageTextNum": 300}])
        if req.url.path.endswith("/etransmessagetexts/200"):
            return httpx.Response(200, json={"EtransMessageTextNum": 200, "MessageText": ACTIVE})
        return httpx.Response(200, json={"MessageText": "ISA*00*...~ST*835*1~"})

    source = OpenDentalStoredEligibility("http://10.0.0.5:30223/api/v1", "DEV", "CUST", transport=httpx.MockTransport(handler))
    resp = source.check_eligibility(request(pms_patient_id="7"))
    assert resp.outcome == "ok" and resp.source == "edi_271:opendental" and resp.raw_text == ACTIVE
    assert normalize(resp.body, resp.source).get("annual_max.remaining") == 1180
    assert source.check_eligibility(request()).outcome == "error"            # no patient to look up


def test_dentalxchange_is_a_stub_and_there_is_no_vyne_adapter():
    from app.adapters.eligibility.dentalxchange import DentalXChangeEligibility

    with pytest.raises(NotImplementedError):
        DentalXChangeEligibility().check_eligibility(request())
    names = [p.name.lower() for p in (Path(__file__).resolve().parents[1] / "app" / "adapters").rglob("*.py")]
    assert not [n for n in names if "vyne" in n or "trellis" in n]


def test_claude_extractor_is_a_stub_marked_external():
    from app.adapters.extractor.claude import ClaudeExtractor

    assert ClaudeExtractor.external is True
    with pytest.raises(NotImplementedError):
        ClaudeExtractor().extract("text", [])


# --------------------------------------------------------------------------- CSV import
def test_csv_import_reads_open_dental_exports():
    pms = CsvImportPMS(str(Path(__file__).resolve().parents[1] / "app" / "fixtures" / "csv"))
    appts = pms.list_upcoming_appointments(date(2026, 12, 9), date(2027, 1, 31))
    assert len(appts) == 8 and all(a.procedures for a in appts)
    first = appts[0]
    cov = pms.get_patient_coverage(first.pms_patient_id)[0]
    assert cov.payer_id and cov.group_number and cov.member_id.startswith("SYN")
    assert pms.get_plan_benefits(cov.pms_plan_id)["annual_max.amount"] > 0
    assert pms.get_fee_schedule(cov.pms_plan_id).fees["D1110"] > 0
    assert pms.get_treatment_planned_procedures(first.pms_patient_id)
    assert len(pms.get_claims(date(2025, 1, 1), date(2027, 1, 1))) == 6
    assert pms.list_upcoming_appointments(date(2030, 1, 1), date(2030, 1, 2)) == []
    with pytest.raises(PmsWritesDisabled):
        pms.write_benefits(cov.pms_plan_id, [])
    with pytest.raises(PmsWritesDisabled):
        pms.mark_verified("1", "benefits")


def test_csv_import_missing_directory_is_empty_not_an_error(tmp_path):
    pms = CsvImportPMS(str(tmp_path / "nope"))
    assert pms.list_upcoming_appointments(date(2026, 1, 1), date(2027, 1, 1)) == []
    assert pms.get_patient_coverage("1") == [] and pms.get_fee_schedule("1") is None
