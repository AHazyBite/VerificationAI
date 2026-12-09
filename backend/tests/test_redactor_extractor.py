from pathlib import Path

import pytest

from app import seed_data as sd
from app.adapters.extractor.base import pdf_to_text
from app.adapters.extractor.mock import MockExtractor
from app.services.redactor import KnownIdentity, redact

FIX = Path(__file__).resolve().parents[1] / "app" / "fixtures" / "extraction"

SAMPLE = """Member Name: Guinevere Abernathy    DOB: 03/03/1991
Subscriber ID: SYN701918   Group #: 3344556
Address: 412 Fixture Lane, Leesburg, VA 20175
Phone: (571) 555-0142   Email: g.abernathy@example.test
SSN: 123-45-6789
Notes: spoke with Guinevere on 12/01/2026; ABERNATHY confirmed. Born March 3, 1991.
Major waiting period: 12 months. Annual Maximum: $2,000.00. Last cleaning 08/20/2026.
"""


def test_redacts_labelled_identifiers():
    out = redact(SAMPLE)
    for secret in ("Guinevere Abernathy", "03/03/1991", "SYN701918", "412 Fixture Lane", "20175",
                   "(571) 555-0142", "g.abernathy@example.test", "123-45-6789"):
        assert secret not in out, secret


def test_known_identity_is_removed_everywhere():
    known = KnownIdentity(names=["Guinevere", "Abernathy"], dobs=["1991-03-03"], ids=["SYN701918"])
    out = redact(SAMPLE, known)
    assert "Guinevere" not in out and "abernathy" not in out.lower().replace("[redacted", "")
    assert "March 3, 1991" not in out and "1991" not in out
    assert "SYN701918" not in out


def test_benefit_content_survives():
    out = redact(SAMPLE, KnownIdentity(names=["Guinevere", "Abernathy"], dobs=["1991-03-03"], ids=["SYN701918"]))
    assert "Major waiting period: 12 months" in out
    assert "Annual Maximum: $2,000.00" in out
    assert "Group #: 3344556" in out
    assert "08/20/2026" in out            # service dates are benefit data, not identity


@pytest.mark.parametrize("text,secret", [
    ("Patient: O'Brien-Smith, Mary Jo", "O'Brien"),
    ("Date of Birth - 1/5/88", "1/5/88"),
    ("Member #: W123456789", "W123456789"),
    ("Policy Holder: Jun Holloway-Tan", "Holloway"),
    ("Call 703.555.0199 for claims", "703.555.0199"),
    ("Mail to 88 North King Street, Suite 200", "88 North King"),
    ("Insured ID XYZ99887766", "XYZ99887766"),
])
def test_patterns(text, secret):
    assert secret not in redact(text)


def test_known_dob_formats():
    known = KnownIdentity(dobs=["1988-01-05"])
    for variant in ("01/05/1988", "1/5/1988", "01-05-1988", "19880105", "January 5, 1988", "Jan 05, 1988", "1988-01-05"):
        assert variant not in redact(f"seen {variant} here", known)


def test_every_seeded_identifier_is_removed_from_every_fixture():
    for path in FIX.glob("*.txt"):
        text = path.read_text()
        for p in sd.PATIENTS:
            known = KnownIdentity(names=[p.first, p.last], dobs=[p.dob], ids=[p.member_id, p.subscriber_id])
            out = redact(text, known)
            assert p.last not in out and p.member_id not in out


# --- extractor ---------------------------------------------------------------
def by_path(results):
    return {r.path: r for r in results}


def test_trellis_paste():
    got = by_path(MockExtractor().extract((FIX / "trellis_cigna.txt").read_text(), []))
    assert got["waiting_period.major"].value == 12
    assert got["waiting_period.basic"].value == 0
    assert got["missing_tooth_clause"].value is True
    assert got["preauth.categories"].value == ["prosthodontics"]
    assert got["frequency.prophy"].value == {"count": 1, "period": "months", "months": 6}
    assert got["frequency.fluoride"].value["age_max"] == 18
    assert got["coinsurance.major"].value == 50
    assert got["annual_max.amount"].value == 2000.0


def test_portal_paste():
    got = by_path(MockExtractor().extract((FIX / "portal_aetna.txt").read_text(), []))
    assert got["downgrade.porcelain_crown_molar"].value is True
    assert got["downgrade.posterior_composite"].value is False
    assert got["missing_tooth_clause"].value is False
    assert got["preauth.categories"].value == ["major", "prosthodontics"]
    assert got["coinsurance.major"].value == 60


def test_uploaded_pdf():
    text = pdf_to_text((FIX / "benefits_delta.pdf").read_bytes())
    got = by_path(MockExtractor().extract(text, []))
    assert got["downgrade.posterior_composite"].value is True
    assert got["waiting_period.basic"].value == 0
    assert got["preauth.categories"].value == []


def test_only_target_fields_are_returned():
    got = MockExtractor().extract((FIX / "trellis_cigna.txt").read_text(), ["waiting_period.major", "missing_tooth_clause"])
    assert sorted(r.path for r in got) == ["missing_tooth_clause", "waiting_period.major"]


def test_each_value_has_confidence_and_source_snippet():
    for result in MockExtractor().extract((FIX / "trellis_cigna.txt").read_text(), []):
        assert 0 < result.confidence <= 1
        assert result.snippet and len(result.snippet) < 200
    got = by_path(MockExtractor().extract((FIX / "trellis_cigna.txt").read_text(), ["waiting_period.major"]))
    assert got["waiting_period.major"].snippet == "Waiting Periods: Major (Crowns): 12 months"


def test_nothing_is_invented_from_unrelated_text():
    assert MockExtractor().extract("Thank you for calling.\nYour reference number is 12345.\nHave a nice day: yes", []) == []
    assert MockExtractor().extract("Waiting Periods\nMajor: see plan document", []) == []


def test_extractor_runs_locally():
    assert MockExtractor.external is False
