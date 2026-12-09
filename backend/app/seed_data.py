"""Synthetic seed data. Every person, ID and date here is invented.

This one module is the "world" behind MockPMS and MockEligibility:
30 patients, 8 plans across 7 payers, fee schedules, treatment plans, claims,
and one case for each scenario the rules must catch.
Dates are offsets from "today" so the demo always has upcoming appointments.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

PRACTICE_NAME = "Leesburg Bright Dental"

# Office (UCR) fees. Synthetic amounts.
OFFICE_FEES = {
    "D0120": 62, "D0140": 85, "D0150": 105, "D0210": 150, "D0220": 34, "D0272": 52,
    "D0274": 72, "D0330": 125, "D1110": 110, "D1120": 78, "D1206": 42, "D1208": 38,
    "D1351": 58, "D2140": 165, "D2150": 205, "D2160": 245, "D2161": 290, "D2330": 185,
    "D2391": 198, "D2392": 255, "D2393": 310, "D2394": 365, "D2740": 1350, "D2750": 1300,
    "D2790": 1250, "D2950": 290, "D3310": 820, "D3320": 960, "D3330": 1220, "D4341": 275,
    "D4342": 190, "D4910": 155, "D5110": 1850, "D5213": 1900, "D6010": 2200,
    "D6240": 1280, "D6750": 1320, "D7140": 195, "D7210": 330, "D7240": 520,
    "D8080": 5800, "D8090": 6200, "D9944": 480,
}


def _ppo(discount: float) -> dict[str, float]:
    return {code: round(fee * discount, 2) for code, fee in OFFICE_FEES.items()}


FEE_SCHEDULES = {
    "FS-OFFICE": {"name": "Office UCR", "fees": dict(OFFICE_FEES)},
    "FS-DELTA": {"name": "Delta Dental PPO", "fees": _ppo(0.72)},
    "FS-CIGNA": {"name": "Cigna DPPO", "fees": _ppo(0.68)},
    "FS-METLIFE": {"name": "MetLife PDP", "fees": _ppo(0.70)},
    "FS-AETNA": {"name": "Aetna PPO", "fees": _ppo(0.66)},
    "FS-GUARDIAN": {"name": "Guardian DentalGuard", "fees": _ppo(0.74)},
    "FS-UHC": {"name": "UHC Dental PPO", "fees": _ppo(0.69)},
    "FS-ANTHEM": {"name": "Anthem Dental Complete", "fees": _ppo(0.71)},
}

PAYERS = {
    "54084": "Delta Dental of Virginia",
    "62308": "Cigna Dental",
    "10134": "MetLife Dental",
    "60054": "Aetna Dental",
    "64246": "Guardian",
    "52133": "UnitedHealthcare Dental",
    "84103": "Anthem BCBS Dental",
}

_STD_FREQ = {
    "exam": {"count": 2, "period": "calendar_year"},
    "prophy": {"count": 1, "period": "months", "months": 6},
    "bitewings": {"count": 1, "period": "calendar_year"},
    "fmx_pano": {"count": 1, "period": "months", "months": 60},
    "fluoride": {"count": 2, "period": "calendar_year", "age_max": 18},
    "sealant": {"count": 1, "period": "months", "months": 36, "age_max": 15},
    "perio_maintenance": {"count": 4, "period": "calendar_year"},
    "srp": {"count": 1, "period": "months", "months": 24},
    "crown": {"count": 1, "period": "months", "months": 60},
    "denture": {"count": 1, "period": "months", "months": 60},
    "bridge": {"count": 1, "period": "months", "months": 60},
}


@dataclass
class SeedPlan:
    key: str
    payer_id: str
    group_number: str
    group_name: str
    plan_name: str
    fee_schedule: str
    # What the mock payer's 271 returns: full | no_frequency | stc35_only
    profile: str = "full"
    year_start_month: int = 1
    annual_max: float = 1500
    deductible: float = 50
    family_deductible: float = 150
    deductible_applies_to: list[str] = field(default_factory=lambda: ["basic", "endo", "perio", "oral_surgery", "major", "prosthodontics"])
    coinsurance: dict[str, int] = field(default_factory=lambda: {
        "diagnostic": 100, "preventive": 100, "basic": 80, "endo": 80, "perio": 80,
        "oral_surgery": 80, "major": 50, "prosthodontics": 50})
    frequency: dict = field(default_factory=lambda: dict(_STD_FREQ))
    waiting: dict[str, int] = field(default_factory=dict)  # months by category; missing = 0
    missing_tooth_clause: bool = False
    downgrade_composite: bool = False
    downgrade_crown: bool = False
    preauth_categories: list[str] = field(default_factory=list)
    ortho_lifetime_max: float | None = None
    ortho_age_limit: int | None = None
    # What Open Dental currently has on file, where it differs from the truth.
    od_overrides: dict = field(default_factory=dict)

    @property
    def pms_plan_id(self) -> str:
        return f"PLN-{self.key}"

    def truth_fields(self) -> dict:
        """Plan-level benefits as canonical field paths (the plan document)."""
        out: dict = {
            "annual_max.amount": self.annual_max,
            "deductible.individual.amount": self.deductible,
            "deductible.family.amount": self.family_deductible,
            "deductible.applies_to": list(self.deductible_applies_to),
            "benefit_period.type": "calendar_year" if self.year_start_month == 1 else "plan_year",
            "benefit_period.start_month": self.year_start_month,
            "missing_tooth_clause": self.missing_tooth_clause,
            "downgrade.posterior_composite": self.downgrade_composite,
            "downgrade.porcelain_crown_molar": self.downgrade_crown,
            "preauth.categories": list(self.preauth_categories),
        }
        for cat, pct in self.coinsurance.items():
            out[f"coinsurance.{cat}"] = pct
        for cat in ("basic", "endo", "perio", "oral_surgery", "major", "prosthodontics", "ortho"):
            if cat == "ortho" and self.ortho_lifetime_max is None:
                continue
            out[f"waiting_period.{cat}"] = self.waiting.get(cat, 0)
        for group, rule in self.frequency.items():
            out[f"frequency.{group}"] = dict(rule)
        if self.ortho_lifetime_max is not None:
            out["ortho.lifetime_max"] = self.ortho_lifetime_max
            out["ortho.age_limit"] = self.ortho_age_limit
            out["coinsurance.ortho"] = 50
        return out


PLANS: dict[str, SeedPlan] = {p.key: p for p in [
    SeedPlan("DELTA-A", "54084", "10010", "Loudoun Valley Schools", "Delta Dental PPO Plus Premier",
             "FS-DELTA", downgrade_composite=True,
             od_overrides={"coinsurance.basic": 70, "annual_max.amount": 1250}),
    SeedPlan("CIGNA-A", "62308", "3344556", "Catoctin Logistics", "Cigna DPPO Advantage",
             "FS-CIGNA", annual_max=2000, waiting={"major": 12, "prosthodontics": 12},
             missing_tooth_clause=True, preauth_categories=["prosthodontics"]),
    SeedPlan("METLIFE-A", "10134", "0098765", "Goose Creek Software", "MetLife PDP Plus",
             "FS-METLIFE", profile="no_frequency"),
    SeedPlan("AETNA-A", "60054", "778812", "Balls Bluff Builders", "Aetna Dental PPO Max 1000",
             "FS-AETNA", annual_max=1000, downgrade_crown=True,
             coinsurance={"diagnostic": 100, "preventive": 100, "basic": 80, "endo": 80, "perio": 80,
                          "oral_surgery": 80, "major": 60, "prosthodontics": 60},
             preauth_categories=["major", "prosthodontics"]),
    SeedPlan("GUARDIAN-A", "64246", "G-55120", "Market Street Bakery", "Guardian DentalGuard Preferred",
             "FS-GUARDIAN", profile="stc35_only"),
    SeedPlan("UHC-A", "52133", "912345", "Dulles Freight Co", "UHC Dental PPO with Ortho",
             "FS-UHC", ortho_lifetime_max=1500, ortho_age_limit=19, preauth_categories=["ortho"]),
    SeedPlan("ANTHEM-A", "84103", "AN-2210", "Town of Hamilton", "Anthem Dental Complete",
             "FS-ANTHEM", year_start_month=7,
             od_overrides={"deductible.individual.amount": 75}),
    SeedPlan("DELTA-B", "54084", "10022", "Ida Lee Fitness", "Delta Dental PPO",
             "FS-DELTA", annual_max=1000),
]}


@dataclass
class SeedPatient:
    n: int
    first: str
    last: str
    dob: str
    plan: str
    day_offset: int | None          # appointment day relative to today; None = no appointment
    codes: list[tuple[str, str | None]]  # (CDT, tooth)
    scenario: str = "clean"
    relationship: str = "self"
    subscriber: tuple[str, str, str] | None = None  # first, last, dob when dependent
    status: str = "active"          # active | inactive
    effective: str = "2023-01-01"
    terminated_days_ago: int | None = None
    max_used: float = 0
    deductible_met: float = 0
    last_service: dict[str, int] = field(default_factory=dict)  # code -> days before today
    fixture: str | None = None      # serve a static fixture instead of a built response
    secondary_plan: str | None = None
    ortho_used: float = 0
    tx_planned: list[tuple[str, str | None]] = field(default_factory=list)  # unscheduled
    new_patient: bool = False
    inconsistent: bool = False      # payer returns remaining > annual max

    @property
    def pms_patient_id(self) -> str:
        return f"PT-{1000 + self.n}"

    @property
    def member_id(self) -> str:
        return f"SYN{700000 + self.n * 137}"

    @property
    def subscriber_id(self) -> str:
        return self.member_id if self.subscriber is None else f"SYN{900000 + self.n * 211}"


P = SeedPatient
PATIENTS: list[SeedPatient] = [
    # --- clean, routine hygiene -------------------------------------------
    P(1, "Marisol", "Quintanilla", "1984-03-14", "DELTA-A", 7, [("D0120", None), ("D1110", None), ("D0274", None)],
      max_used=220, deductible_met=50, last_service={"D1110": 200, "D0120": 200, "D0274": 400}),
    P(2, "Thaddeus", "Brockhurst", "1971-11-02", "DELTA-A", 7, [("D0120", None), ("D1110", None)],
      max_used=0, last_service={"D1110": 230, "D0120": 230}),
    P(3, "Oyelaran", "Adebayo-Finch", "1990-07-22", "ANTHEM-A", 8, [("D0120", None), ("D1110", None)],
      max_used=140, last_service={"D1110": 210, "D0120": 210}),
    P(4, "Henrietta", "Vandersloot", "1965-01-30", "UHC-A", 8, [("D0120", None), ("D1110", None), ("D0274", None)],
      max_used=310, deductible_met=50, last_service={"D1110": 190, "D0120": 190, "D0274": 380}),
    P(5, "Caspian", "Wetherell", "2016-05-09", "DELTA-A", 9, [("D0120", None), ("D1120", None), ("D1206", None)],
      relationship="child", subscriber=("Rosalind", "Wetherell", "1986-09-17"),
      last_service={"D1120": 220, "D0120": 220, "D1206": 220}),
    P(6, "Ingrid", "Solbakken", "1958-12-12", "ANTHEM-A", 9, [("D4910", None)],
      max_used=465, deductible_met=50, last_service={"D4910": 100}),
    P(7, "Desmond", "Achterberg", "1979-08-03", "UHC-A", 10, [("D0120", None), ("D1110", None)],
      last_service={"D1110": 260, "D0120": 260}),
    P(8, "Priyanka", "Ramaswamy-Holt", "1993-02-27", "DELTA-B", 10, [("D0150", None), ("D0210", None), ("D1110", None)],
      new_patient=True),
    # --- named scenarios ---------------------------------------------------
    P(9, "Leopold", "Farnsworth-Okoye", "1982-06-18", "METLIFE-A", 7, [("D0120", None), ("D1110", None)],
      scenario="inactive", status="inactive", terminated_days_ago=40, fixture="inactive"),
    P(10, "Wilhelmina", "Castellanos", "1975-10-05", "GUARDIAN-A", 7, [("D2392", "19"), ("D0220", None)],
      scenario="partial", max_used=300, fixture="partial"),
    P(11, "Bartholomew", "Nakagawa", "1968-04-21", "DELTA-B", 8, [("D0120", None), ("D1110", None)],
      scenario="payer_error", fixture="payer_error"),
    P(12, "Seraphina", "Dlamini", "1988-09-09", "DELTA-B", 8, [("D0120", None), ("D1110", None)],
      scenario="timeout", fixture="timeout"),
    P(13, "Evander", "Pruitt-Lindqvist", "1977-12-01", "DELTA-A", 9, [("D0120", None), ("D1110", None)],
      scenario="frequency", max_used=180, last_service={"D1110": 95, "D0120": 95}),
    P(14, "Guinevere", "Abernathy", "1991-03-03", "CIGNA-A", 9, [("D2740", "30"), ("D2950", "30")],
      scenario="waiting_period", effective="2026-09-01", deductible_met=0),
    P(15, "Montgomery", "Zielinski", "1983-07-15", "DELTA-A", 10, [("D2392", "30"), ("D2391", "29")],
      scenario="downgrade", max_used=410, deductible_met=50),
    P(16, "Clementine", "Okafor-Reyes", "1969-05-25", "CIGNA-A", 10, [("D6750", "3"), ("D6240", "4"), ("D6750", "5")],
      scenario="missing_tooth", effective="2021-01-01", max_used=120, deductible_met=50),
    P(17, "Algernon", "Whitlock", "1962-02-14", "AETNA-A", 7, [("D2740", "19"), ("D2950", "19")],
      scenario="preauth", max_used=150, deductible_met=50),
    P(18, "Rosalind", "Wetherell", "1986-09-17", "DELTA-A", 9, [("D0120", None), ("D1110", None)],
      scenario="cob", secondary_plan="METLIFE-A", last_service={"D1110": 220, "D0120": 220}),
    P(19, "Ignatius", "Papadakis", "1955-08-08", "AETNA-A", 8, [("D2740", "3"), ("D2950", "3")],
      scenario="max_exceeded", max_used=820, deductible_met=50),
    P(20, "Philippa", "Underhill-Nwosu", "1996-11-19", "ANTHEM-A", 10, [("D2330", "8")],
      scenario="inconsistent", inconsistent=True, max_used=100),
    P(21, "Florian", "Echeverria", "2012-04-04", "UHC-A", 8, [("D8080", None)],
      scenario="ortho", relationship="child", subscriber=("Matteo", "Echeverria", "1980-01-12"), ortho_used=0),
    P(22, "Beatrix", "Holloway-Tan", "2017-10-10", "UHC-A", 7, [("D0120", None), ("D1120", None), ("D1351", "3"), ("D1351", "14")],
      relationship="child", subscriber=("Jun", "Holloway-Tan", "1985-06-06"),
      last_service={"D1120": 215, "D0120": 215}),
    P(23, "Cornelius", "Vanterpool", "1973-01-17", "METLIFE-A", 9, [("D0120", None), ("D1110", None), ("D0274", None)],
      scenario="gap_fill", max_used=90),
    P(24, "Anneliese", "Marchetti", "1987-06-30", "CIGNA-A", 7, [("D3330", "14"), ("D2950", "14")],
      effective="2020-01-01", max_used=260, deductible_met=50,
      tx_planned=[("D2740", "14")]),
    # --- refresh (tomorrow), same-day, and outside the window --------------
    P(25, "Hyacinth", "Balasubramanian", "1980-12-24", "DELTA-A", 1, [("D0120", None), ("D1110", None)],
      max_used=75, last_service={"D1110": 240, "D0120": 240}),
    P(26, "Rutherford", "Amankwah", "1966-09-28", "ANTHEM-A", 1, [("D7140", "17")],
      max_used=540, deductible_met=50),
    P(27, "Odalys", "Fitzgerald-Moreno", "1998-05-16", "UHC-A", 0, [("D0140", None), ("D0220", None)],
      new_patient=True),
    P(28, "Barnaby", "Krishnamurthy", "1970-07-07", "DELTA-B", 0, [("D4341", None)],
      max_used=200, deductible_met=50),
    P(29, "Xiomara", "Lindholm", "1989-02-02", "AETNA-A", 16, [("D0120", None), ("D1110", None)],
      max_used=95, tx_planned=[("D2392", "30"), ("D2391", "31")]),
    # --- no appointment: unscheduled treatment plan (year-end list) --------
    P(30, "Zebulon", "Achebe-Larsson", "1976-03-11", "DELTA-A", None, [],
      max_used=260, deductible_met=50, tx_planned=[("D2740", "30"), ("D2950", "30"), ("D2392", "18")]),
]

# Extra unscheduled treatment for the year-end list.
PATIENTS[0].tx_planned = [("D2392", "14")]
PATIENTS[3].tx_planned = [("D2740", "19"), ("D2950", "19")]
PATIENTS[5].tx_planned = [("D4341", None)]


def patient_by_member_id(member_id: str) -> SeedPatient | None:
    for p in PATIENTS:
        if p.member_id == member_id:
            return p
    return None


def appointment_time(p: SeedPatient, today: date) -> datetime | None:
    if p.day_offset is None:
        return None
    hour = 8 + (p.n % 8)
    from app.core.timeutil import tz
    return datetime.combine(today + timedelta(days=p.day_offset), time(hour, 30 if p.n % 2 else 0), tzinfo=tz())


# Synthetic claims for the roadmap tables (Phases 5-9).
def claims(today: date) -> list[dict]:
    out = []
    reasons = [
        ("frequency", "N130", "Frequency limitation exceeded"),
        ("missing_attachment", "N704", "Radiograph required"),
        ("waiting_period", "N216", "Service not covered until waiting period is satisfied"),
        (None, None, None),
        (None, None, None),
    ]
    for i, p in enumerate(PATIENTS[:20]):
        plan = PLANS[p.plan]
        code = "D1110" if i % 3 else "D2392"
        fee = OFFICE_FEES[code]
        category, rcode, rtext = reasons[i % len(reasons)]
        dos = today - timedelta(days=60 + i * 9)
        denied = category is not None and i % 2 == 0
        out.append({
            "pms_claim_id": f"CLM-{5000 + i}",
            "pms_patient_id": p.pms_patient_id,
            "pms_plan_id": plan.pms_plan_id,
            "payer_id": plan.payer_id,
            "status": "denied" if denied else "paid",
            "date_of_service": dos,
            "date_sent": dos + timedelta(days=2),
            "date_received": dos + timedelta(days=16 + i % 12),
            "claim_fee": fee,
            "insurance_paid": 0 if denied else round(fee * 0.7, 2),
            "procedures": [{"cdt_code": code, "tooth": None, "fee": fee,
                            "insurance_paid": 0 if denied else round(fee * 0.7, 2),
                            "status": "denied" if denied else "paid"}],
            "denial": {"category": category, "reason_code": rcode, "reason_text": rtext,
                       "denied_on": dos + timedelta(days=16)} if denied else None,
        })
    return out
