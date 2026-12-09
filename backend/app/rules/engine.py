"""Procedure-aware rules. Each rule looks only at fields relevant to the
scheduled CDT codes and returns flags with severity block / warn / info.
A rule that lacks the data it needs returns nothing: missing data is handled
by gap fill and shown as Unknown, never guessed.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date

from app.breakdown import BenefitBreakdown, field_label, is_plan_level
from app.cdt import (
    DOWNGRADE_ALTERNATE, FREQUENCY_GROUPS, MOLARS, PORCELAIN_CROWNS, POSTERIOR_COMPOSITES,
    category_for, frequency_group, is_prosthetic_replacing_teeth,
)

BLOCK, WARN, INFO = "block", "warn", "info"


@dataclass
class FlagResult:
    code: str
    severity: str
    message: str
    cdt_code: str | None = None
    data: dict = field(default_factory=dict)


@dataclass
class RuleContext:
    breakdown: BenefitBreakdown
    procedures: list[dict]                 # [{code, tooth, fee}]
    appointment_date: date
    pms_current: dict = field(default_factory=dict)
    has_secondary_on_file: bool = False
    patient_age: int | None = None
    eligibility_outcome: str = "ok"        # ok | payer_error | timeout | error
    approved_preauth_codes: set[str] = field(default_factory=set)
    estimated_insurance: float | None = None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y += d.year
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _iso(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def benefit_year_start(on: date, start_month: int) -> date:
    year = on.year if on.month >= start_month else on.year - 1
    return date(year, start_month, 1)


# ---------------------------------------------------------------------------
def rule_eligibility(ctx: RuleContext) -> list[FlagResult]:
    bd, out = ctx.breakdown, []
    status = bd.get("eligibility.status")
    if status == "inactive":
        out.append(FlagResult("coverage_inactive", BLOCK, "Coverage is inactive."))
    elif status is None:
        reason = {"timeout": "the payer did not respond in time",
                  "payer_error": "the payer returned an error"}.get(ctx.eligibility_outcome, "no electronic response")
        out.append(FlagResult("eligibility_unavailable", BLOCK,
                              f"Coverage status could not be confirmed: {reason}.",
                              data={"outcome": ctx.eligibility_outcome}))
    effective, term = _iso(bd.get("eligibility.effective_date")), _iso(bd.get("eligibility.termination_date"))
    if effective and ctx.appointment_date < effective:
        out.append(FlagResult("coverage_dates", BLOCK,
                              f"Coverage starts {effective.isoformat()}, after the appointment date.",
                              data={"effective_date": effective.isoformat()}))
    if term and ctx.appointment_date > term and status != "inactive":
        out.append(FlagResult("coverage_dates", BLOCK,
                              f"Coverage ended {term.isoformat()}, before the appointment date.",
                              data={"termination_date": term.isoformat()}))
    return out


def next_eligible_date(rule: dict, last: date, start_month: int = 1) -> date | None:
    """Earliest date the service is payable again. Only computable when the
    limit is one per period; for higher counts we would need full history."""
    if rule.get("count") != 1:
        return None
    period = rule.get("period")
    if period == "months":
        return add_months(last, int(rule.get("months") or 0))
    if period == "calendar_year":
        return date(last.year + 1, 1, 1)
    if period == "benefit_year":
        return add_months(benefit_year_start(last, start_month), 12)
    return None


def latest_service_in_group(bd: BenefitBreakdown, group: str) -> tuple[str, date] | None:
    best = None
    for code in FREQUENCY_GROUPS[group]:
        d = _iso(bd.get(f"last_service.{code}"))
        if d and (best is None or d > best[1]):
            best = (code, d)
    return best


def rule_frequency(ctx: RuleContext) -> list[FlagResult]:
    out, seen = [], set()
    start_month = int(ctx.breakdown.get("benefit_period.start_month") or 1)
    for proc in ctx.procedures:
        code = proc["code"]
        group = frequency_group(code)
        if not group or group in seen:
            continue
        seen.add(group)
        rule = ctx.breakdown.get(f"frequency.{group}")
        if not isinstance(rule, dict):
            continue
        age_max = rule.get("age_max")
        if age_max is not None and ctx.patient_age is not None and ctx.patient_age > age_max:
            out.append(FlagResult("age_limit", WARN, f"{code} is covered through age {age_max}; patient is {ctx.patient_age}.",
                                  cdt_code=code, data={"age_max": age_max}))
        last = latest_service_in_group(ctx.breakdown, group)
        if last is None:
            continue
        last_code, last_date = last
        if rule.get("period") == "lifetime":
            out.append(FlagResult("frequency_exceeded", WARN,
                                  f"{code} is limited to {rule.get('count')} per lifetime; {last_code} was done {last_date.isoformat()}.",
                                  cdt_code=code, data={"last_service": last_date.isoformat()}))
            continue
        eligible = next_eligible_date(rule, last_date, start_month)
        if eligible is not None:
            if ctx.appointment_date < eligible:
                out.append(FlagResult(
                    "frequency_exceeded", WARN,
                    f"{code} exceeds the frequency limit. Last {last_code} on {last_date.isoformat()}; "
                    f"next eligible {eligible.isoformat()}.",
                    cdt_code=code,
                    data={"last_service": last_date.isoformat(), "next_eligible": eligible.isoformat()}))
        else:
            in_period = (last_date.year == ctx.appointment_date.year if rule.get("period") == "calendar_year"
                         else last_date >= benefit_year_start(ctx.appointment_date, start_month)
                         if rule.get("period") == "benefit_year"
                         else add_months(last_date, int(rule.get("months") or 0)) > ctx.appointment_date)
            if in_period:
                out.append(FlagResult(
                    "frequency_check_count", INFO,
                    f"{code} is limited to {rule.get('count')} per period and {last_code} was done "
                    f"{last_date.isoformat()}. Confirm how many have been used.",
                    cdt_code=code, data={"last_service": last_date.isoformat()}))
    return out


def rule_waiting_period(ctx: RuleContext) -> list[FlagResult]:
    out, seen = [], set()
    effective = _iso(ctx.breakdown.get("eligibility.effective_date"))
    for proc in ctx.procedures:
        cat = category_for(proc["code"])
        if cat is None or cat in seen:
            continue
        months = ctx.breakdown.get(f"waiting_period.{cat}")
        if not months:
            continue
        seen.add(cat)
        if effective is None:
            out.append(FlagResult("waiting_period", WARN,
                                  f"{cat} has a {months}-month waiting period and the effective date is unknown.",
                                  cdt_code=proc["code"], data={"category": cat, "months": months}))
            continue
        ends = add_months(effective, int(months))
        if ctx.appointment_date < ends:
            out.append(FlagResult("waiting_period", WARN,
                                  f"{proc['code']} is in {cat}, which has a {months}-month waiting period until {ends.isoformat()}.",
                                  cdt_code=proc["code"],
                                  data={"category": cat, "months": months, "ends": ends.isoformat()}))
    return out


def downgrade_applies(bd: BenefitBreakdown, proc: dict) -> str | None:
    """Alternate CDT code this procedure will be paid as, if a downgrade applies."""
    code, tooth = proc["code"], str(proc.get("tooth") or "")
    if code in POSTERIOR_COMPOSITES and bd.get("downgrade.posterior_composite") is True:
        return DOWNGRADE_ALTERNATE[code]
    if code in PORCELAIN_CROWNS and bd.get("downgrade.porcelain_crown_molar") is True and tooth in MOLARS:
        return DOWNGRADE_ALTERNATE[code]
    return None


def rule_downgrade(ctx: RuleContext) -> list[FlagResult]:
    out = []
    for proc in ctx.procedures:
        alternate = downgrade_applies(ctx.breakdown, proc)
        if alternate:
            out.append(FlagResult("downgrade", WARN,
                                  f"{proc['code']} will be paid at the {alternate} rate (downgrade).",
                                  cdt_code=proc["code"], data={"paid_as": alternate}))
    return out


def rule_missing_tooth(ctx: RuleContext) -> list[FlagResult]:
    if ctx.breakdown.get("missing_tooth_clause") is not True:
        return []
    codes = [p["code"] for p in ctx.procedures if is_prosthetic_replacing_teeth(p["code"])]
    if not codes:
        return []
    return [FlagResult("missing_tooth_clause", WARN,
                       "Missing tooth clause may apply: confirm the tooth was extracted while covered by this plan.",
                       cdt_code=codes[0], data={"codes": sorted(set(codes))})]


def rule_preauth(ctx: RuleContext) -> list[FlagResult]:
    categories = ctx.breakdown.get("preauth.categories") or []
    codes = ctx.breakdown.get("preauth.codes") or []
    out, seen = [], set()
    for proc in ctx.procedures:
        code = proc["code"]
        if code in seen:
            continue
        if code in codes or category_for(code) in categories:
            seen.add(code)
            if code in ctx.approved_preauth_codes:
                out.append(FlagResult("preauth_approved", INFO, f"Pre-authorization for {code} is approved.", cdt_code=code))
            else:
                out.append(FlagResult("preauth_required", WARN, f"Pre-authorization is required for {code}.", cdt_code=code))
    return out


def rule_max_vs_estimate(ctx: RuleContext) -> list[FlagResult]:
    remaining = ctx.breakdown.get("annual_max.remaining")
    if remaining is None or ctx.estimated_insurance is None:
        return []
    if ctx.estimated_insurance > float(remaining) + 0.005:
        return [FlagResult("max_exceeded", WARN,
                           f"Remaining annual maximum (${float(remaining):,.2f}) is below the estimated insurance "
                           f"portion before the cap (${ctx.estimated_insurance:,.2f}).",
                           data={"remaining": float(remaining), "uncapped_insurance": ctx.estimated_insurance})]
    return []


def rule_cob(ctx: RuleContext) -> list[FlagResult]:
    payer_says = ctx.breakdown.get("cob.other_coverage") is True
    if payer_says and not ctx.has_secondary_on_file:
        return [FlagResult("cob", WARN, "The payer reports other coverage, but no secondary plan is on file.")]
    if payer_says or ctx.has_secondary_on_file:
        return [FlagResult("cob", INFO, "Secondary coverage is indicated. Coordinate benefits.")]
    return []


def rule_consistency(ctx: RuleContext) -> list[FlagResult]:
    bd, out = ctx.breakdown, []
    amount, remaining = bd.get("annual_max.amount"), bd.get("annual_max.remaining")
    if amount is not None and remaining is not None and float(remaining) > float(amount) + 0.005:
        out.append(FlagResult("inconsistent_data", WARN, "Remaining annual maximum is greater than the annual maximum.",
                              data={"fields": ["annual_max.remaining", "annual_max.amount"]}))
    for who in ("individual", "family"):
        ded, met = bd.get(f"deductible.{who}.amount"), bd.get(f"deductible.{who}.met")
        rem = bd.get(f"deductible.{who}.remaining")
        if ded is not None and met is not None and float(met) > float(ded) + 0.005:
            out.append(FlagResult("inconsistent_data", WARN, f"Deductible met ({who}) is greater than the deductible.",
                                  data={"fields": [f"deductible.{who}.met", f"deductible.{who}.amount"]}))
        if ded is not None and rem is not None and float(rem) > float(ded) + 0.005:
            out.append(FlagResult("inconsistent_data", WARN, f"Deductible remaining ({who}) is greater than the deductible.",
                                  data={"fields": [f"deductible.{who}.remaining", f"deductible.{who}.amount"]}))
    for path, value in bd.with_prefix("coinsurance.").items():
        try:
            bad = not (0 <= float(value) <= 100)
        except (TypeError, ValueError):
            bad = True
        if bad:
            out.append(FlagResult("inconsistent_data", WARN, f"Plan-paid percent for {path} is outside 0 to 100.",
                                  data={"fields": [f"coinsurance.{path}"]}))
    return out


def values_differ(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) > 0.005
    except (TypeError, ValueError):
        if isinstance(a, list) and isinstance(b, list):
            return sorted(map(str, a)) != sorted(map(str, b))
        return a != b


def rule_differs_from_pms(ctx: RuleContext) -> list[FlagResult]:
    changed = [path for path, current in ctx.pms_current.items()
               if is_plan_level(path) and ctx.breakdown.has(path)
               and values_differ(ctx.breakdown.get(path), current)]
    if not changed:
        return []
    labels = ", ".join(field_label(p) for p in sorted(changed)[:4])
    more = f" and {len(changed) - 4} more" if len(changed) > 4 else ""
    return [FlagResult("differs_from_pms", INFO,
                       f"New data differs from Open Dental: {labels}{more}.", data={"fields": sorted(changed)})]


PRE_ESTIMATE_RULES = [rule_eligibility, rule_frequency, rule_waiting_period, rule_downgrade,
                      rule_missing_tooth, rule_preauth, rule_cob, rule_consistency, rule_differs_from_pms]


def run_rules(ctx: RuleContext) -> list[FlagResult]:
    out: list[FlagResult] = []
    for rule in PRE_ESTIMATE_RULES:
        out.extend(rule(ctx))
    out.extend(rule_max_vs_estimate(ctx))
    return out
