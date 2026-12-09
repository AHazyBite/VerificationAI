"""Every rule, in isolation."""
from datetime import date

from app.breakdown import BenefitBreakdown
from app.rules import engine as r

APPT = date(2026, 12, 17)


def bd(**fields) -> BenefitBreakdown:
    out = BenefitBreakdown()
    for path, value in fields.items():
        out.set(path.replace("__", "."), value, "edi_271:stedi")
    return out


def ctx(breakdown, codes, **kw) -> r.RuleContext:
    procs = [{"code": c[0], "tooth": c[1]} if isinstance(c, tuple) else {"code": c, "tooth": None} for c in codes]
    return r.RuleContext(breakdown=breakdown, procedures=procs, appointment_date=APPT, **kw)


def codes(flags) -> list[tuple[str, str]]:
    return [(f.code, f.severity) for f in flags]


# --- eligibility -----------------------------------------------------------
def test_inactive_coverage_blocks():
    assert codes(r.rule_eligibility(ctx(bd(eligibility__status="inactive"), ["D1110"]))) == [("coverage_inactive", "block")]


def test_unknown_status_blocks_with_reason():
    flags = r.rule_eligibility(ctx(bd(), ["D1110"], eligibility_outcome="timeout"))
    assert codes(flags) == [("eligibility_unavailable", "block")]
    assert "did not respond" in flags[0].message


def test_plan_dates_must_cover_the_appointment():
    after = bd(eligibility__status="active", eligibility__effective_date="2027-01-01")
    assert codes(r.rule_eligibility(ctx(after, ["D1110"]))) == [("coverage_dates", "block")]
    ended = bd(eligibility__status="active", eligibility__termination_date="2026-11-30")
    assert codes(r.rule_eligibility(ctx(ended, ["D1110"]))) == [("coverage_dates", "block")]
    fine = bd(eligibility__status="active", eligibility__effective_date="2023-01-01",
              eligibility__termination_date="2026-12-31")
    assert r.rule_eligibility(ctx(fine, ["D1110"])) == []


# --- frequency -------------------------------------------------------------
def test_frequency_months_shows_next_eligible_date():
    b = bd(frequency__prophy={"count": 1, "period": "months", "months": 6}, last_service__D1110="2026-09-05")
    flags = r.rule_frequency(ctx(b, ["D1110"]))
    assert codes(flags) == [("frequency_exceeded", "warn")]
    assert flags[0].data["next_eligible"] == "2027-03-05"
    assert "2027-03-05" in flags[0].message


def test_frequency_ok_when_past_next_eligible():
    b = bd(frequency__prophy={"count": 1, "period": "months", "months": 6}, last_service__D1110="2026-06-01")
    assert r.rule_frequency(ctx(b, ["D1110"])) == []


def test_frequency_uses_any_code_in_the_group():
    # A child cleaning (D1120) counts against the adult cleaning (D1110) limit.
    b = bd(frequency__prophy={"count": 1, "period": "months", "months": 6}, last_service__D1120="2026-10-01")
    assert codes(r.rule_frequency(ctx(b, ["D1110"]))) == [("frequency_exceeded", "warn")]


def test_frequency_calendar_year_single():
    b = bd(frequency__bitewings={"count": 1, "period": "calendar_year"}, last_service__D0274="2026-02-10")
    flags = r.rule_frequency(ctx(b, ["D0274"]))
    assert flags[0].data["next_eligible"] == "2027-01-01"
    last_year = bd(frequency__bitewings={"count": 1, "period": "calendar_year"}, last_service__D0274="2025-11-10")
    assert r.rule_frequency(ctx(last_year, ["D0274"])) == []


def test_frequency_benefit_year():
    b = bd(frequency__bitewings={"count": 1, "period": "benefit_year"}, last_service__D0274="2026-08-10",
           benefit_period__start_month=7)
    assert r.rule_frequency(ctx(b, ["D0274"]))[0].data["next_eligible"] == "2027-07-01"


def test_frequency_multiple_per_period_asks_to_confirm_count():
    b = bd(frequency__exam={"count": 2, "period": "calendar_year"}, last_service__D0120="2026-05-01")
    assert codes(r.rule_frequency(ctx(b, ["D0120"]))) == [("frequency_check_count", "info")]


def test_frequency_needs_both_rule_and_history():
    assert r.rule_frequency(ctx(bd(frequency__prophy={"count": 1, "period": "months", "months": 6}), ["D1110"])) == []
    assert r.rule_frequency(ctx(bd(last_service__D1110="2026-12-01"), ["D1110"])) == []


def test_age_limit():
    b = bd(frequency__fluoride={"count": 2, "period": "calendar_year", "age_max": 18})
    assert codes(r.rule_frequency(ctx(b, ["D1206"], patient_age=34))) == [("age_limit", "warn")]
    assert r.rule_frequency(ctx(b, ["D1206"], patient_age=10)) == []


def test_add_months_clamps_day():
    assert r.add_months(date(2026, 8, 31), 6) == date(2027, 2, 28)


# --- waiting period --------------------------------------------------------
def test_waiting_period_active():
    b = bd(waiting_period__major=12, eligibility__effective_date="2026-09-01")
    flags = r.rule_waiting_period(ctx(b, [("D2740", "30")]))
    assert codes(flags) == [("waiting_period", "warn")]
    assert flags[0].data["ends"] == "2027-09-01"


def test_waiting_period_satisfied_or_other_category():
    b = bd(waiting_period__major=12, eligibility__effective_date="2024-01-01")
    assert r.rule_waiting_period(ctx(b, [("D2740", "30")])) == []
    b = bd(waiting_period__major=12, eligibility__effective_date="2026-09-01")
    assert r.rule_waiting_period(ctx(b, ["D1110"])) == []
    assert r.rule_waiting_period(ctx(bd(waiting_period__major=0), [("D2740", "30")])) == []


def test_waiting_period_unknown_effective_date_still_warns():
    assert codes(r.rule_waiting_period(ctx(bd(waiting_period__major=6), [("D2740", "30")]))) == [("waiting_period", "warn")]


# --- downgrade, missing tooth, pre-auth -------------------------------------
def test_downgrade_posterior_composite():
    flags = r.rule_downgrade(ctx(bd(downgrade__posterior_composite=True), [("D2392", "30")]))
    assert codes(flags) == [("downgrade", "warn")] and flags[0].data["paid_as"] == "D2150"
    assert r.rule_downgrade(ctx(bd(downgrade__posterior_composite=False), [("D2392", "30")])) == []
    assert r.rule_downgrade(ctx(bd(downgrade__posterior_composite=True), [("D2330", "8")])) == []


def test_downgrade_porcelain_crown_only_on_molars():
    b = bd(downgrade__porcelain_crown_molar=True)
    assert r.rule_downgrade(ctx(b, [("D2740", "19")]))[0].data["paid_as"] == "D2790"
    assert r.rule_downgrade(ctx(b, [("D2740", "8")])) == []


def test_missing_tooth_clause():
    b = bd(missing_tooth_clause=True)
    assert codes(r.rule_missing_tooth(ctx(b, [("D6240", "4"), ("D6750", "3")]))) == [("missing_tooth_clause", "warn")]
    assert r.rule_missing_tooth(ctx(b, [("D2740", "30")])) == []          # a crown replaces no tooth
    assert r.rule_missing_tooth(ctx(bd(missing_tooth_clause=False), [("D6240", "4")])) == []


def test_preauth_required_and_approved():
    b = bd(preauth__categories=["major"])
    assert codes(r.rule_preauth(ctx(b, [("D2740", "19"), "D1110"]))) == [("preauth_required", "warn")]
    approved = r.rule_preauth(ctx(b, [("D2740", "19")], approved_preauth_codes={"D2740"}))
    assert codes(approved) == [("preauth_approved", "info")]
    assert codes(r.rule_preauth(ctx(bd(preauth__codes=["D4341"]), ["D4341"]))) == [("preauth_required", "warn")]


# --- money and consistency ---------------------------------------------------
def test_remaining_max_below_estimate():
    b = bd(annual_max__remaining=180)
    assert codes(r.rule_max_vs_estimate(ctx(b, [], estimated_insurance=540.0))) == [("max_exceeded", "warn")]
    assert r.rule_max_vs_estimate(ctx(b, [], estimated_insurance=180.0)) == []
    assert r.rule_max_vs_estimate(ctx(b, [], estimated_insurance=None)) == []


def test_cob():
    assert codes(r.rule_cob(ctx(bd(cob__other_coverage=True), []))) == [("cob", "warn")]
    assert codes(r.rule_cob(ctx(bd(cob__other_coverage=True), [], has_secondary_on_file=True))) == [("cob", "info")]
    assert codes(r.rule_cob(ctx(bd(), [], has_secondary_on_file=True))) == [("cob", "info")]
    assert r.rule_cob(ctx(bd(), [])) == []


def test_internal_consistency():
    assert len(r.rule_consistency(ctx(bd(annual_max__amount=1000, annual_max__remaining=1400), []))) == 1
    assert len(r.rule_consistency(ctx(bd(deductible__individual__amount=50, deductible__individual__met=75), []))) == 1
    assert len(r.rule_consistency(ctx(bd(coinsurance__basic=120), []))) == 1
    assert len(r.rule_consistency(ctx(bd(coinsurance__basic=-5), []))) == 1
    ok = bd(annual_max__amount=1000, annual_max__remaining=1000, deductible__individual__amount=50,
            deductible__individual__met=50, coinsurance__basic=80, coinsurance__diagnostic=100, coinsurance__major=0)
    assert r.rule_consistency(ctx(ok, [])) == []


def test_differs_from_open_dental():
    b = bd(coinsurance__basic=80, annual_max__amount=1500, annual_max__remaining=900)
    flags = r.rule_differs_from_pms(ctx(b, [], pms_current={"coinsurance.basic": 70, "annual_max.amount": 1500.0,
                                                           "annual_max.remaining": 1}))
    assert codes(flags) == [("differs_from_pms", "info")]
    assert flags[0].data["fields"] == ["coinsurance.basic"]   # patient-specific fields are not compared
    assert r.rule_differs_from_pms(ctx(b, [], pms_current={"coinsurance.basic": 80})) == []


def test_run_rules_combines_everything():
    b = bd(eligibility__status="inactive", missing_tooth_clause=True)
    found = {f.code for f in r.run_rules(ctx(b, [("D6240", "4")]))}
    assert {"coverage_inactive", "missing_tooth_clause"} <= found
