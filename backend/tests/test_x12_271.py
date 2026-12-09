"""Raw X12 271 -> the same shape Stedi returns -> the same normalizer."""
import pytest

from app.breakdown import SRC_OD271
from app.services.normalizer import normalize
from app.services.x12_271 import X12ParseError, parse_271, split_segments

ISA = "ISA*00*          *00*          *ZZ*CLAIMCONNECT   *ZZ*LEESBURGBRIGHT *261209*0915*^*00501*000000101*0*P*:~"


def x12(*segments: str) -> str:
    body = ["GS*HB*CLAIMCONNECT*LEESBURGBRIGHT*20261209*0915*1*X*005010X279A1", "ST*271*0001*005010X279A1",
            "BHT*0022*11*RUN42*20261209*0915", *segments, "SE*99*0001", "GE*1*1", "IEA*1*000000101"]
    return ISA + "~".join(body) + "~"


ACTIVE = x12(
    "HL*1**20*1", "NM1*PR*2*DELTA DENTAL OF VIRGINIA*****PI*54084",
    "HL*2*1*21*1", "NM1*1P*2*LEESBURG BRIGHT DENTAL*****XX*1999999984",
    "HL*3*2*22*0", "NM1*IL*1*SYNTHETIC*PERSON****MI*SYN000001",
    "REF*6P*10010*LOUDOUN VALLEY SCHOOLS", "REF*18*PPO1*DELTA DENTAL PPO PLUS PREMIER",
    "DTP*346*D8*20260101", "DTP*356*D8*20230101",
    "EB*1*IND*35**DELTA DENTAL PPO PLUS PREMIER",
    "EB*C*IND*35***23*50*****Y",
    "EB*C*IND*35***29*20*****Y",
    "EB*C*FAM*35***23*150*****Y",
    "EB*C*IND*35***23*100*****N",
    "EB*F*IND*35***23*1500*****Y", "MSG*ANNUAL MAXIMUM",
    "EB*F*IND*35***29*1180*****Y",
    "EB*A*IND*23^41*****0****Y",           # one EB, two service types
    "EB*A*IND*25*****.2****Y",
    "EB*A*IND*25*****.4****N",
    "EB*A*IND*36*****.5***Y*Y",             # prior auth required
    "EB*F*IND**********Y*AD:D1110", "HSD*VS*1***34*6", "DTP*304*D8*20260602",
    "EB*R**35", "LS*2120", "NM1*SEP*2*METLIFE DENTAL", "LE*2120",
)


def test_split_reads_delimiters_from_isa():
    segments, component, repetition = split_segments(ACTIVE)
    assert component == ":" and repetition == "^"
    assert segments[0][0] == "ISA" and segments[-1][0] == "IEA"


def test_parse_produces_stedi_shape():
    body = parse_271(ACTIVE)
    assert body["payerId"] == "54084"
    assert body["payer"]["name"]["organization"] == "DELTA DENTAL OF VIRGINIA"
    assert body["subscriber"]["memberId"] == "SYN000001"
    assert body["subscriber"]["additionalInformation"]["group"]["number"] == "10010"
    assert body["subscriber"]["dates"]["plan"]["start"] == "2026-01-01"
    benefits = body["plans"][0]["benefits"]
    assert benefits["statuses"][0]["status"] == "ACTIVE_COVERAGE"
    assert {e["service"]["value"] for e in benefits["coInsurance"]} == {"23", "41", "25", "36"}
    cdt = next(e for e in benefits["limitations"] if e.get("service", {}).get("system") == "CDT")
    assert cdt["service"]["value"] == "D1110"
    assert cdt["serviceLimits"][0]["delivery"] == {"quantity": {"qualifier": "VISITS", "value": "1"},
                                                   "period": {"qualifier": "MONTH", "value": "6"}}
    assert cdt["dates"]["latestVisit"]["start"] == "2026-06-02"
    assert body["errors"] == []


def test_parsed_271_normalizes_like_stedi_json():
    bd = normalize(parse_271(ACTIVE), SRC_OD271)
    assert bd.get("eligibility.status") == "active"
    assert bd.get("eligibility.effective_date") == "2023-01-01"
    assert bd.get("eligibility.group_number") == "10010"
    assert bd.get("eligibility.plan_name") == "DELTA DENTAL PPO PLUS PREMIER"
    assert bd.get("annual_max.amount") == 1500 and bd.get("annual_max.remaining") == 1180
    assert bd.get("deductible.individual.amount") == 50      # not the out-of-network 100
    assert bd.get("deductible.individual.remaining") == 20
    assert bd.get("deductible.family.amount") == 150
    assert bd.get("coinsurance.diagnostic") == 100 and bd.get("coinsurance.preventive") == 100
    assert bd.get("coinsurance.basic") == 80                 # not the out-of-network 60
    assert bd.get("coinsurance.major") == 50
    assert bd.get("preauth.categories") == ["major"]
    assert bd.get("frequency.prophy") == {"count": 1, "period": "months", "months": 6}
    assert bd.get("last_service.D1110") == "2026-06-02"
    assert bd.get("cob.other_coverage") is True
    assert all(fv.source == SRC_OD271 for fv in bd.fields.values())


def test_inactive():
    text = x12("HL*1**20*1", "NM1*PR*2*METLIFE*****PI*10134", "HL*3*2*22*0", "NM1*IL*1*S*P****MI*SYN2",
               "DTP*357*D8*20261031", "EB*6*IND*35")
    bd = normalize(parse_271(text), SRC_OD271)
    assert bd.get("eligibility.status") == "inactive"
    assert bd.get("eligibility.termination_date") == "2026-10-31"


def test_date_range_and_dependent():
    text = x12("HL*1**20*1", "NM1*PR*2*UHC*****PI*52133", "HL*3*2*22*1", "NM1*IL*1*S*P****MI*SYN3",
               "HL*4*3*23*0", "NM1*03*1*S*C", "REF*6P*912345", "DTP*307*RD8*20260101-20261231", "EB*1*IND*35")
    body = parse_271(text)
    assert body["dependent"]["dates"]["eligibility"] == {"start": "2026-01-01", "end": "2026-12-31"}
    bd = normalize(body, SRC_OD271)
    assert bd.get("eligibility.relationship") == "dependent"
    assert bd.get("eligibility.group_number") == "912345"


def test_aaa_rejection_becomes_an_error():
    text = x12("HL*1**20*1", "NM1*PR*2*DELTA*****PI*54084", "HL*3*2*22*0", "NM1*IL*1*S*P****MI*BAD", "AAA*Y**75*C")
    body = parse_271(text)
    assert body["errors"] == [{"code": "75", "description": "Subscriber/Insured Not Found",
                               "followupAction": "Please Correct and Resubmit", "location": "SUBSCRIBER"}]
    assert body["plans"] == []


def test_other_delimiters():
    alt = ACTIVE.replace("*", "|").replace("~", "\n")
    alt = alt[:105] + "\n" + alt[106:]
    assert normalize(parse_271(alt), SRC_OD271).get("annual_max.amount") == 1500


@pytest.mark.parametrize("bad", ["", "hello", "ISA*short~",
                                 ISA + "GS*HP*A*B~ST*835*0001~SE*1*0001~GE*1*1~IEA*1*1~"])
def test_rejects_non_271(bad):
    with pytest.raises(X12ParseError):
        parse_271(bad)
