"""Stedi-shaped eligibility JSON -> canonical BenefitBreakdown.

Traps this handles (see Stedi's eligibility docs):
- A co-insurance row's percent is the PATIENT's share, as a fraction.
  Plan-paid % = 100 - percent * 100.
- timePeriod separates the annual amount (CALENDAR_YEAR / SERVICE_YEAR /
  CONTRACT) from what is left (REMAINING).
- In-network and out-of-network arrive as separate rows. We read in-network
  rows only and never substitute an out-of-network value.
- Procedure-level detail arrives on rows whose service is a CDT code:
  frequency in serviceLimits, history in dates.latestVisit.
- A general (STC 35) co-insurance row says nothing about categories, so it
  is not mapped. The category stays Unknown and goes to gap fill.
"""
from __future__ import annotations

from typing import Iterable

from app.breakdown import BenefitBreakdown
from app.cdt import STC_CATEGORY, category_for, frequency_group

ANNUAL_PERIODS = {"CALENDAR_YEAR", "SERVICE_YEAR", "CONTRACT", "YEAR", "YEARS"}
PLAN_YEAR_PERIODS = {"SERVICE_YEAR", "CONTRACT"}
REMAINING_PERIODS = {"REMAINING", "LIFETIME_REMAINING"}
GENERAL_STCS = {"35", "30"}
ALL_ARRAYS = ("statuses", "coInsurance", "coPayment", "deductible", "limitations", "outOfPocket",
              "benefitDescription", "otherPayers", "other")


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _in_network(entry: dict) -> bool:
    indicator = (entry.get("network") or {}).get("indicator")
    return indicator in (None, "IN_NETWORK", "IN_AND_OUT_OF_NETWORK", "UNKNOWN")


def _service(entry: dict) -> tuple[str | None, str | None]:
    service = entry.get("service") or {}
    return service.get("system"), service.get("value")


def _individual(entry: dict) -> bool:
    return entry.get("coverageLevel") in (None, "INDIVIDUAL", "EMPLOYEE_ONLY")


def _entries(plans: list[dict], array: str) -> Iterable[dict]:
    for plan in plans:
        for entry in (plan.get("benefits") or {}).get(array) or []:
            if isinstance(entry, dict):
                yield entry


def normalize(body: dict, source: str) -> BenefitBreakdown:
    bd = BenefitBreakdown()
    plans = [p for p in body.get("plans") or [] if isinstance(p, dict)]

    def put(path: str, value, confidence: float = 1.0) -> None:
        bd.set(path, value, source, confidence=confidence)

    # --- who and when ------------------------------------------------------
    subscriber = body.get("subscriber") or {}
    dependent = body.get("dependent")
    person = dependent if isinstance(dependent, dict) and dependent else subscriber
    put("eligibility.relationship", "dependent" if person is dependent else "subscriber")
    dates = person.get("dates") or subscriber.get("dates") or {}
    eligibility_dates = dates.get("eligibility") or {}
    plan_dates = dates.get("plan") or {}
    policy_dates = dates.get("policy") or {}
    put("eligibility.effective_date",
        eligibility_dates.get("start") or policy_dates.get("start") or plan_dates.get("start"))
    put("eligibility.termination_date", eligibility_dates.get("end") or policy_dates.get("end"))

    info = person.get("additionalInformation") or subscriber.get("additionalInformation") or {}
    group = info.get("group") or {}
    put("eligibility.group_number", group.get("number") or info.get("groupNumber"))
    put("eligibility.group_name", group.get("name"))
    plan_name = next((p.get("name") for p in plans if p.get("name")), None)
    if not plan_name:
        plan_name = (info.get("plan") or {}).get("name")
    if not plan_name:
        plan_name = next((e.get("planCoverageDescription") for e in _entries(plans, "statuses")
                          if e.get("planCoverageDescription")), None)
    put("eligibility.plan_name", plan_name)
    put("eligibility.payer_name", ((body.get("payer") or {}).get("name") or {}).get("organization"))

    # --- status ------------------------------------------------------------
    statuses = [str(e.get("status", "")) for e in _entries(plans, "statuses")]
    has_any_benefit = any(True for arr in ("coInsurance", "deductible", "limitations") for _ in _entries(plans, arr))
    if any(s.startswith("ACTIVE") for s in statuses):
        put("eligibility.status", "active")
    elif any(s.startswith("INACTIVE") for s in statuses):
        put("eligibility.status", "inactive")
    elif has_any_benefit:
        # Stedi: a response that lists benefits for the service means active coverage.
        put("eligibility.status", "active", confidence=0.8)

    # --- annual maximum and ortho lifetime ----------------------------------
    for entry in _entries(plans, "limitations"):
        system, value = _service(entry)
        amount = _num(entry.get("amount"))
        period = entry.get("timePeriod")
        if amount is None or system != "STC" or not _in_network(entry) or not _individual(entry):
            continue
        if value in GENERAL_STCS:
            if period in ANNUAL_PERIODS:
                put("annual_max.amount", amount)
                put("benefit_period.type", "plan_year" if period in PLAN_YEAR_PERIODS else "calendar_year")
            elif period in REMAINING_PERIODS:
                put("annual_max.remaining", amount)
        elif value == "38":
            if period == "LIFETIME":
                put("ortho.lifetime_max", amount)
            elif period in REMAINING_PERIODS:
                put("ortho.remaining", amount)
    if bd.has("annual_max.amount") and bd.has("annual_max.remaining"):
        used = bd.get("annual_max.amount") - bd.get("annual_max.remaining")
        if used >= 0:
            put("annual_max.used", round(used, 2))
    if bd.has("ortho.lifetime_max") and bd.has("ortho.remaining"):
        used = bd.get("ortho.lifetime_max") - bd.get("ortho.remaining")
        if used >= 0:
            put("ortho.used", round(used, 2))
    plan_start = plan_dates.get("start")
    if plan_start and len(plan_start) >= 7 and bd.has("benefit_period.type"):
        put("benefit_period.start_month", int(plan_start[5:7]))

    # --- deductible --------------------------------------------------------
    category_deductibles: dict[str, float] = {}
    for entry in _entries(plans, "deductible"):
        system, value = _service(entry)
        amount = _num(entry.get("amount"))
        period = entry.get("timePeriod")
        if amount is None or system != "STC" or not _in_network(entry):
            continue
        level = entry.get("coverageLevel")
        who = "family" if level == "FAMILY" else "individual" if _individual(entry) else None
        if who is None:
            continue
        if value in GENERAL_STCS:
            if period in ANNUAL_PERIODS:
                put(f"deductible.{who}.amount", amount)
            elif period in REMAINING_PERIODS:
                put(f"deductible.{who}.remaining", amount)
        elif value in STC_CATEGORY and who == "individual" and period in ANNUAL_PERIODS:
            category_deductibles[STC_CATEGORY[value]] = amount
    for who in ("individual", "family"):
        amount, remaining = bd.get(f"deductible.{who}.amount"), bd.get(f"deductible.{who}.remaining")
        if amount is not None and remaining is not None and amount - remaining >= 0:
            put(f"deductible.{who}.met", round(amount - remaining, 2))
    if category_deductibles:
        put("deductible.applies_to", sorted(c for c, amt in category_deductibles.items() if amt > 0))

    # --- co-insurance, pre-auth, frequency, history -------------------------
    preauth_seen = False
    preauth_categories: list[str] = []
    by_category: dict[str, float] = {}
    by_code_category: dict[str, float] = {}
    for array in ("coInsurance", "limitations", "benefitDescription", "coPayment", "other"):
        for entry in _entries(plans, array):
            system, value = _service(entry)
            if not _in_network(entry):
                continue
            if array == "coInsurance":
                percent = _num(entry.get("percent"))
                if percent is not None and 0 <= percent <= 1 and _individual(entry):
                    plan_pays = round(100 - percent * 100, 2)
                    plan_pays = int(plan_pays) if float(plan_pays).is_integer() else plan_pays
                    if system == "STC" and value in STC_CATEGORY:
                        by_category[STC_CATEGORY[value]] = plan_pays
                    elif system == "CDT" and category_for(value or ""):
                        by_code_category.setdefault(category_for(value), plan_pays)
            auth = entry.get("priorAuthIndicator") or entry.get("authOrCertIndicator")
            if auth is not None and system == "STC" and value in STC_CATEGORY:
                preauth_seen = True
                if str(auth).upper() in ("REQUIRED", "Y", "TRUE"):
                    category = STC_CATEGORY[value]
                    if category not in preauth_categories:
                        preauth_categories.append(category)
            if system == "CDT" and value:
                _procedure_detail(bd, put, value.upper(), entry)
            elif system == "STC" and value == "38":
                for limit in entry.get("serviceLimits") or []:
                    if limit.get("ageMaximum") is not None:
                        put("ortho.age_limit", int(limit["ageMaximum"]))
    for category, pct in by_category.items():
        put(f"coinsurance.{category}", pct)
    for category, pct in by_code_category.items():
        if category not in by_category:
            # Inferred from a single procedure row, so flagged as less certain.
            put(f"coinsurance.{category}", pct, confidence=0.7)
    if preauth_seen:
        put("preauth.categories", sorted(preauth_categories))

    # --- other coverage ----------------------------------------------------
    for array in ALL_ARRAYS:
        for entry in _entries(plans, array):
            if array == "otherPayers":
                put("cob.other_coverage", True)
            for related in entry.get("relatedEntities") or []:
                if str(related.get("type", "")).endswith("_PAYER") and related.get("type") != "PAYER":
                    put("cob.other_coverage", True)
    return bd


def _procedure_detail(bd: BenefitBreakdown, put, code: str, entry: dict) -> None:
    latest = ((entry.get("dates") or {}).get("latestVisit") or {}).get("start")
    if latest:
        put(f"last_service.{code}", latest)
    group = frequency_group(code)
    if not group:
        return
    rule: dict = {}
    for limit in entry.get("serviceLimits") or []:
        if limit.get("ageMaximum") is not None:
            rule["age_max"] = int(limit["ageMaximum"])
        if limit.get("ageMinimum") is not None:
            rule["age_min"] = int(limit["ageMinimum"])
        delivery = limit.get("delivery") or {}
        quantity, period = delivery.get("quantity") or {}, delivery.get("period") or {}
        count, span = _num(quantity.get("value")), _num(period.get("value"))
        qualifier = str(period.get("qualifier", "")).upper()
        if count is None or not qualifier:
            continue
        rule["count"] = int(count)
        if qualifier in ("MONTH", "MONTHS"):
            rule.update(period="months", months=int(span or 1))
        elif qualifier in ("YEAR", "YEARS"):
            rule.update(period="months", months=int(span or 1) * 12)
        elif qualifier == "CALENDAR_YEAR":
            rule["period"] = "calendar_year"
        elif qualifier in ("SERVICE_YEAR", "CONTRACT"):
            rule["period"] = "benefit_year"
        elif qualifier == "LIFETIME":
            rule["period"] = "lifetime"
        else:
            rule.pop("count")
    if "count" in rule and "period" in rule:
        put(f"frequency.{group}", rule)
