"""Estimate math, with worked examples."""
from app.breakdown import BenefitBreakdown
from app.services.estimates import DISCLAIMER, estimate_visit

FEES = {"D0120": 45.0, "D1110": 80.0, "D2392": 180.0, "D2150": 140.0, "D2740": 900.0, "D2790": 800.0,
        "D2950": 200.0, "D8080": 5000.0}
ALL = ["basic", "endo", "perio", "oral_surgery", "major", "prosthodontics"]


def plan(**overrides) -> BenefitBreakdown:
    base = {
        "eligibility.status": "active", "annual_max.remaining": 1500, "deductible.individual.remaining": 50,
        "deductible.applies_to": ALL, "coinsurance.diagnostic": 100, "coinsurance.preventive": 100,
        "coinsurance.basic": 80, "coinsurance.major": 50,
    }
    base.update(overrides)
    bd = BenefitBreakdown()
    for path, value in base.items():
        bd.set(path, value, "edi_271:stedi")
    return bd


def procs(*items):
    return [{"code": code, "tooth": tooth, "fee": FEES.get(code)} for code, tooth in items]


def test_preventive_visit_no_deductible():
    """Exam $45 + cleaning $80 at 100%, deductible does not apply: patient $0."""
    est = estimate_visit(procs(("D0120", None), ("D1110", None)), plan(), FEES)
    assert est.complete
    assert (est.total_fee, est.insurance_total, est.patient_total) == (125.0, 125.0, 0.0)
    assert all(line.deductible_applied == 0 for line in est.lines)


def test_deductible_is_applied_before_coinsurance():
    """Filling $180, $50 deductible left, plan pays 80%.
    (180 - 50) x 80% = 104 insurance; patient 180 - 104 = 76."""
    est = estimate_visit(procs(("D2392", "30")), plan(), FEES)
    line = est.lines[0]
    assert line.deductible_applied == 50.0
    assert line.insurance == 104.0
    assert line.patient == 76.0


def test_deductible_carries_across_lines_once():
    """Buildup $200 then crown $900, 50%, $50 deductible left.
    Buildup: (200 - 50) x 50% = 75. Crown: 900 x 50% = 450. Patient 1100 - 525 = 575."""
    est = estimate_visit(procs(("D2950", "19"), ("D2740", "19")), plan(), FEES)
    assert [line.deductible_applied for line in est.lines] == [50.0, 0.0]
    assert [line.insurance for line in est.lines] == [75.0, 450.0]
    assert est.patient_total == 575.0


def test_insurance_is_capped_at_remaining_maximum():
    """Crown $900 at 50% = $450, but only $180 of the annual max is left.
    Insurance 180; patient 900 - 180 = 720."""
    est = estimate_visit(procs(("D2740", "19")), plan(**{"annual_max.remaining": 180, "deductible.individual.remaining": 0}), FEES)
    assert est.lines[0].insurance == 180.0 and est.lines[0].patient == 720.0
    assert "Limited by remaining annual maximum" in est.lines[0].notes
    assert est.uncapped_insurance == 450.0   # what the max rule compares against


def test_cap_is_shared_across_lines():
    """$300 max left. Buildup 200 x 50% = 100 (200 left). Crown 900 x 50% = 450 -> capped to 200."""
    est = estimate_visit(procs(("D2950", "19"), ("D2740", "19")),
                         plan(**{"annual_max.remaining": 300, "deductible.individual.remaining": 0}), FEES)
    assert [line.insurance for line in est.lines] == [100.0, 200.0]
    assert est.insurance_total == 300.0 and est.patient_total == 800.0


def test_downgrade_pays_on_the_alternate_fee():
    """Composite $180 downgraded to amalgam $140, deductible met, 80%.
    Insurance 140 x 80% = 112; patient pays the rest of the composite fee: 180 - 112 = 68."""
    bd = plan(**{"downgrade.posterior_composite": True, "deductible.individual.remaining": 0})
    line = estimate_visit(procs(("D2392", "30")), bd, FEES).lines[0]
    assert (line.paid_as, line.basis, line.insurance, line.patient) == ("D2150", 140.0, 112.0, 68.0)


def test_crown_downgrade_only_on_a_molar():
    bd = plan(**{"downgrade.porcelain_crown_molar": True, "deductible.individual.remaining": 0})
    molar = estimate_visit(procs(("D2740", "19")), bd, FEES).lines[0]
    front = estimate_visit(procs(("D2740", "8")), bd, FEES).lines[0]
    assert (molar.insurance, molar.patient) == (400.0, 500.0)     # 800 x 50%
    assert (front.insurance, front.patient) == (450.0, 450.0)     # 900 x 50%


def test_deductible_skipped_for_categories_it_does_not_apply_to():
    est = estimate_visit(procs(("D1110", None), ("D2392", "30")), plan(), FEES)
    assert [line.deductible_applied for line in est.lines] == [0.0, 50.0]


def test_unknown_inputs_give_unknown_not_a_guess():
    bd = plan()
    del bd.fields["coinsurance.major"]
    est = estimate_visit(procs(("D1110", None), ("D2740", "19")), bd, FEES)
    assert not est.complete
    assert est.patient_total is None and est.insurance_total is None
    assert est.lines[0].patient == 0.0                 # the known line is still shown
    assert est.lines[1].patient is None and est.lines[1].missing == ["coinsurance.major"]
    assert est.total_fee == 980.0


def test_unknown_remaining_max_or_deductible():
    bd = plan()
    del bd.fields["annual_max.remaining"]
    del bd.fields["deductible.individual.remaining"]
    est = estimate_visit(procs(("D2392", "30")), bd, FEES)
    assert set(est.lines[0].missing) == {"annual_max.remaining", "deductible.individual.remaining"}


def test_unknown_where_deductible_applies_matters_only_if_some_is_left():
    bd = plan()
    del bd.fields["deductible.applies_to"]
    assert estimate_visit(procs(("D2392", "30")), bd, FEES).lines[0].missing == ["deductible.applies_to"]
    bd.set("deductible.individual.remaining", 0, "manual")
    assert estimate_visit(procs(("D2392", "30")), bd, FEES).complete


def test_inactive_coverage_patient_pays_office_fee():
    est = estimate_visit([{"code": "D1110", "tooth": None, "fee": 110.0}], plan(**{"eligibility.status": "inactive"}), FEES)
    assert (est.insurance_total, est.patient_total) == (0.0, 110.0)


def test_not_covered_codes_are_patient_responsibility():
    est = estimate_visit(procs(("D0120", None), ("D1110", None)), plan(), FEES,
                         not_covered={"D1110": "Frequency limit: not payable on this date"})
    assert (est.insurance_total, est.patient_total) == (45.0, 80.0)


def test_ortho_uses_lifetime_maximum_not_annual():
    """Ortho $5000 at 50% = 2500, lifetime $1500 left: insurance 1500, annual max untouched."""
    bd = plan(**{"coinsurance.ortho": 50, "ortho.remaining": 1500, "deductible.individual.remaining": 0})
    est = estimate_visit(procs(("D8080", None), ("D2392", "30")), bd, FEES)
    assert est.lines[0].insurance == 1500.0 and est.lines[0].patient == 3500.0
    assert est.lines[1].insurance == 144.0
    assert est.uncapped_insurance == 144.0


def test_missing_fee():
    est = estimate_visit([{"code": "D9999", "tooth": None, "fee": None}], plan(), FEES)
    assert not est.complete and est.lines[0].missing == ["fee"]


def test_rounding_to_cents():
    line = estimate_visit(procs(("D2392", "30")), plan(**{"coinsurance.basic": 33.33, "deductible.individual.remaining": 0}), FEES).lines[0]
    assert line.insurance == 59.99 and line.patient == 120.01


def test_disclaimer_wording():
    assert DISCLAIMER == "Estimate, not a guarantee of payment."
