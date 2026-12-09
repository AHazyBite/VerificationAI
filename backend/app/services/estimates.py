"""Patient cost estimates. "Estimate, not a guarantee of payment."

Per scheduled code, in order:
  1. fee          = plan fee schedule amount (falls back to the office fee)
  2. basis        = fee, or the alternate code's fee when a downgrade applies
  3. deductible   = min(remaining deductible, basis) when the deductible
                    applies to the code's category
  4. insurance    = (basis - deductible) x plan-paid %
  5. cap          = insurance is limited to the remaining annual maximum
                    (orthodontics: the remaining ortho lifetime maximum instead)
  6. patient      = fee - insurance
The deductible and annual maximum carry across the lines of the visit.
If any input for a line is Unknown the line has no amounts and the visit
totals are Unknown. Nothing is assumed.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.breakdown import BenefitBreakdown
from app.cdt import category_for, cdt_name
from app.rules.engine import downgrade_applies

DISCLAIMER = "Estimate, not a guarantee of payment."


@dataclass
class EstimateLine:
    code: str
    description: str
    tooth: str | None
    category: str | None
    fee: float | None
    basis: float | None = None
    paid_as: str | None = None
    plan_pct: float | None = None
    deductible_applied: float | None = None
    insurance: float | None = None
    patient: float | None = None
    notes: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


@dataclass
class EstimateResult:
    lines: list[EstimateLine]
    total_fee: float | None
    insurance_total: float | None
    patient_total: float | None
    uncapped_insurance: float | None
    complete: bool

    def lines_json(self) -> list[dict]:
        return [asdict(line) for line in self.lines]


def _r(x: float) -> float:
    return round(x + 1e-9, 2)


def estimate_visit(procedures: list[dict], bd: BenefitBreakdown, plan_fees: dict[str, float],
                   not_covered: dict[str, str] | None = None) -> EstimateResult:
    """not_covered: {CDT code: reason} for codes a rule found will not be paid
    (frequency limit, active waiting period)."""
    not_covered = not_covered or {}
    inactive = bd.get("eligibility.status") == "inactive"
    ded_remaining = bd.get("deductible.individual.remaining")
    max_remaining = bd.get("annual_max.remaining")
    applies_to = bd.get("deductible.applies_to")
    ded_left = float(ded_remaining) if ded_remaining is not None else None
    max_left = float(max_remaining) if max_remaining is not None else None
    ortho_remaining = bd.get("ortho.remaining")
    ortho_left = float(ortho_remaining) if ortho_remaining is not None else None

    lines: list[EstimateLine] = []
    uncapped_total = 0.0
    complete = True
    for proc in procedures:
        code = proc["code"]
        category = category_for(code)
        # Without active coverage the contracted fee does not apply: use the office fee.
        fee = proc.get("fee") if inactive and proc.get("fee") is not None else plan_fees.get(code, proc.get("fee"))
        line = EstimateLine(code=code, description=cdt_name(code), tooth=proc.get("tooth"),
                            category=category, fee=_r(float(fee)) if fee is not None else None)
        lines.append(line)
        if fee is None:
            line.missing.append("fee")
            complete = False
            continue
        fee = float(fee)

        if inactive:
            line.plan_pct, line.deductible_applied, line.insurance, line.patient = 0, 0.0, 0.0, _r(fee)
            line.notes.append("Coverage inactive")
            continue
        if code in not_covered:
            line.deductible_applied, line.insurance, line.patient = 0.0, 0.0, _r(fee)
            line.notes.append(not_covered[code])
            continue
        if category is None:
            line.missing.append("category")
            complete = False
            continue

        pct = bd.get(f"coinsurance.{category}")
        if pct is None:
            line.missing.append(f"coinsurance.{category}")
        if ded_left is None:
            line.missing.append("deductible.individual.remaining")
        elif ded_left > 0 and applies_to is None:
            line.missing.append("deductible.applies_to")
        is_ortho = category == "ortho"
        if is_ortho and ortho_left is None:
            line.missing.append("ortho.remaining")
        elif not is_ortho and max_left is None:
            line.missing.append("annual_max.remaining")

        basis = fee
        alternate = downgrade_applies(bd, proc)
        if alternate:
            alt_fee = plan_fees.get(alternate)
            if alt_fee is None:
                line.missing.append(f"fee for {alternate}")
            else:
                basis = min(fee, float(alt_fee))
                line.paid_as = alternate
                line.notes.append(f"Downgraded: paid as {alternate}")
        if line.missing:
            complete = False
            continue

        pct = float(pct)
        ded = 0.0
        if ded_left > 0 and category in (applies_to or []):
            ded = min(ded_left, basis)
        insurance = (basis - ded) * pct / 100.0
        if is_ortho:
            if insurance > ortho_left:
                insurance = ortho_left
                line.notes.append("Limited by remaining ortho lifetime maximum")
            ortho_left -= insurance
        else:
            uncapped_total += insurance
            if insurance > max_left:
                insurance = max_left
                line.notes.append("Limited by remaining annual maximum")
            max_left -= insurance
        ded_left -= ded

        line.basis, line.plan_pct = _r(basis), pct
        line.deductible_applied, line.insurance = _r(ded), _r(insurance)
        line.patient = _r(fee - insurance)

    fees = [line.fee for line in lines if line.fee is not None]
    total_fee = _r(sum(fees)) if len(fees) == len(lines) else None
    if complete:
        insurance_total = _r(sum(line.insurance or 0 for line in lines))
        patient_total = _r(sum(line.patient or 0 for line in lines))
    else:
        insurance_total = patient_total = None
    return EstimateResult(lines, total_fee, insurance_total, patient_total,
                          _r(uncapped_total) if complete else None, complete)
