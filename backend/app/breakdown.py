"""Canonical BenefitBreakdown.

Every payer is normalized into one flat map of field path -> FieldValue.
A field that nobody supplied is simply absent and is shown as "Unknown".
Nothing in this codebase invents a value for a missing field.

Field paths
-----------
eligibility.status                 active | inactive
eligibility.effective_date         ISO date
eligibility.termination_date       ISO date
eligibility.plan_name / group_name / group_number / payer_name
eligibility.relationship           subscriber | dependent
eligibility.network_status         in_network | out_of_network
benefit_period.type                calendar_year | plan_year
benefit_period.start_month         1-12
annual_max.amount / used / remaining
deductible.individual.amount / met / remaining
deductible.family.amount / met / remaining
deductible.applies_to              list of categories
coinsurance.<category>             plan-paid percent, 0-100
frequency.<group>                  {count, period, months, age_min, age_max}
last_service.<CDT code>            ISO date
waiting_period.<category>          months (0 = none)
missing_tooth_clause               true | false
downgrade.posterior_composite      true | false  (paid as amalgam)
downgrade.porcelain_crown_molar    true | false  (paid as metal crown)
preauth.categories                 list of categories that need pre-auth
preauth.codes                      list of CDT codes that need pre-auth
ortho.lifetime_max / used / remaining / age_limit
cob.other_coverage                 true | false
notes                              free text
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

SRC_STEDI = "edi_271:stedi"
SRC_OD271 = "edi_271:opendental"
SRC_CACHE = "plan_cache"
SRC_MANUAL = "manual"
SRC_DOC_PREFIX = "document_extraction:"  # + trellis | portal | pdf

CATEGORIES = [
    "diagnostic", "preventive", "basic", "endo", "perio",
    "oral_surgery", "major", "prosthodontics", "ortho",
]

# Fields that describe the plan (same for everyone on payer + group) and so
# may be cached. Everything else is patient-specific and always fetched fresh.
PLAN_LEVEL_PREFIXES = (
    "coinsurance.", "frequency.", "waiting_period.", "downgrade.", "preauth.",
    "benefit_period.",
)
PLAN_LEVEL_EXACT = {
    "annual_max.amount", "deductible.individual.amount", "deductible.family.amount",
    "deductible.applies_to", "missing_tooth_clause", "ortho.lifetime_max",
    "ortho.age_limit",
}


FREQUENCY_GROUP_NAMES = ["exam", "prophy", "bitewings", "fmx_pano", "fluoride", "sealant",
                         "perio_maintenance", "srp", "crown", "denture", "bridge"]
# Every plan-level field a benefits document can supply. One paste fills the
# plan cache for everyone on the plan, not just the fields one patient needed.
ALL_PLAN_LEVEL_FIELDS = (
    [f"coinsurance.{c}" for c in CATEGORIES]
    + [f"waiting_period.{c}" for c in CATEGORIES if c not in ("diagnostic", "preventive")]
    + [f"frequency.{g}" for g in FREQUENCY_GROUP_NAMES]
    + ["missing_tooth_clause", "downgrade.posterior_composite", "downgrade.porcelain_crown_molar",
       "preauth.categories", "annual_max.amount", "deductible.individual.amount",
       "deductible.family.amount", "ortho.lifetime_max", "ortho.age_limit"]
)


def is_plan_level(path: str) -> bool:
    return path in PLAN_LEVEL_EXACT or path.startswith(PLAN_LEVEL_PREFIXES)


class FieldValue(BaseModel):
    value: Any
    source: str
    origin: str | None = None      # original source when source == plan_cache
    confidence: float = 1.0
    as_of: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    snippet_id: int | None = None
    snippet: str | None = None     # transient; persisted into source_snippets


class BenefitBreakdown(BaseModel):
    fields: dict[str, FieldValue] = Field(default_factory=dict)

    def get(self, path: str, default: Any = None) -> Any:
        fv = self.fields.get(path)
        return default if fv is None else fv.value

    def has(self, path: str) -> bool:
        return path in self.fields

    def set(self, path: str, value: Any, source: str, **kw) -> None:
        if value is None:
            return
        self.fields[path] = FieldValue(value=value, source=source, **kw)

    def merge(self, other: "BenefitBreakdown", overwrite: bool = True) -> None:
        for path, fv in other.fields.items():
            if overwrite or path not in self.fields:
                self.fields[path] = fv

    def with_prefix(self, prefix: str) -> dict[str, Any]:
        return {p[len(prefix):]: fv.value for p, fv in self.fields.items() if p.startswith(prefix)}

    def to_json(self) -> dict:
        return {"fields": {p: fv.model_dump(exclude={"snippet"}) for p, fv in self.fields.items()}}

    @classmethod
    def from_json(cls, data: dict | None) -> "BenefitBreakdown":
        return cls(fields={p: FieldValue(**v) for p, v in (data or {}).get("fields", {}).items()})


FIELD_LABELS = {
    "eligibility.status": "Coverage status",
    "eligibility.effective_date": "Effective date",
    "eligibility.termination_date": "Termination date",
    "eligibility.plan_name": "Plan name",
    "eligibility.group_name": "Group name",
    "eligibility.group_number": "Group number",
    "eligibility.payer_name": "Payer",
    "eligibility.relationship": "Subscriber / dependent",
    "eligibility.network_status": "Network status",
    "benefit_period.type": "Benefit period",
    "benefit_period.start_month": "Benefit year start month",
    "annual_max.amount": "Annual maximum",
    "annual_max.used": "Annual maximum used",
    "annual_max.remaining": "Annual maximum remaining",
    "deductible.individual.amount": "Individual deductible",
    "deductible.individual.met": "Individual deductible met",
    "deductible.individual.remaining": "Individual deductible remaining",
    "deductible.family.amount": "Family deductible",
    "deductible.family.met": "Family deductible met",
    "deductible.family.remaining": "Family deductible remaining",
    "deductible.applies_to": "Deductible applies to",
    "missing_tooth_clause": "Missing tooth clause",
    "downgrade.posterior_composite": "Downgrade: posterior composite to amalgam",
    "downgrade.porcelain_crown_molar": "Downgrade: porcelain crown on molar to metal",
    "preauth.categories": "Pre-authorization required (categories)",
    "preauth.codes": "Pre-authorization required (codes)",
    "ortho.lifetime_max": "Ortho lifetime maximum",
    "ortho.used": "Ortho lifetime used",
    "ortho.remaining": "Ortho lifetime remaining",
    "ortho.age_limit": "Ortho age limit",
    "cob.other_coverage": "Other coverage on file (COB)",
    "notes": "Notes",
}

_CATEGORY_LABEL = {
    "diagnostic": "Diagnostic", "preventive": "Preventive", "basic": "Basic restorative",
    "endo": "Endodontics", "perio": "Periodontics", "oral_surgery": "Oral surgery",
    "major": "Major", "prosthodontics": "Prosthodontics", "ortho": "Orthodontics",
}
_GROUP_LABEL = {
    "exam": "Exams", "prophy": "Cleanings", "bitewings": "Bitewings", "fmx_pano": "FMX / pano",
    "fluoride": "Fluoride", "sealant": "Sealants", "perio_maintenance": "Perio maintenance",
    "srp": "Scaling and root planing", "crown": "Crown replacement",
    "denture": "Denture replacement", "bridge": "Bridge replacement",
}


def field_label(path: str) -> str:
    if path in FIELD_LABELS:
        return FIELD_LABELS[path]
    head, _, tail = path.partition(".")
    if head == "coinsurance":
        return f"Plan pays %: {_CATEGORY_LABEL.get(tail, tail)}"
    if head == "waiting_period":
        return f"Waiting period (months): {_CATEGORY_LABEL.get(tail, tail)}"
    if head == "frequency":
        return f"Frequency: {_GROUP_LABEL.get(tail, tail)}"
    if head == "last_service":
        return f"Last service date: {tail}"
    return path
