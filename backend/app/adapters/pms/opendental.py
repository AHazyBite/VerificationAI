"""OpenDentalApiPMS: Open Dental's official REST API via the API Service on the LAN.

API Service: http://{db-server-ip}:30223/api/v1, header
"Authorization: ODFHIR {DeveloperKey}/{CustomerKey}". Not throttled in this mode.

Phase 2 wires the read side against the real server. Phase 4 turns on writes.
Write methods exist but raise PmsWritesDisabled unless OD_WRITE_ENABLED=true.

Field names follow https://www.opendental.com/site/apispecification.html.
TODO(phase2): confirm the CovCats endpoint and EbenefitCat values against the
office's Open Dental version before go-live.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

import httpx

from app.adapters.pms.base import (
    BenefitChange, PmsAppointment, PmsCoverage, PmsFeeSchedule, PmsPlannedProcedure,
    PmsWritesDisabled,
)

# Open Dental covcat.EbenefitCat -> our category
EBENEFIT_CATEGORY = {
    "Diagnostic": "diagnostic", "DiagnosticXRay": "diagnostic", "RoutinePreventive": "preventive",
    "Restorative": "basic", "Endodontics": "endo", "Periodontics": "perio",
    "OralSurgery": "oral_surgery", "Crowns": "major", "Prosthodontics": "prosthodontics",
    "Orthodontics": "ortho",
}
_RELATIONSHIP = {"Self": "self", "Spouse": "spouse", "Child": "child"}
_CLAIM_STATUS = {"U": "unsent", "H": "unsent", "W": "unsent", "S": "sent", "R": "received", "I": "received"}


def _date(value: str | None) -> date | None:
    if not value or value.startswith("0001"):
        return None
    return date.fromisoformat(value[:10])


class OpenDentalApiPMS:
    name = "opendental"

    def __init__(self, base_url: str, developer_key: str, customer_key: str,
                 write_enabled: bool = False, transport: httpx.BaseTransport | None = None):
        self.write_enabled = write_enabled
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"ODFHIR {developer_key}/{customer_key}",
                     "Content-Type": "application/json"},
            timeout=60.0, transport=transport,
        )
        self._covcats: dict[int, str] | None = None

    # -- helpers -----------------------------------------------------------
    def _get(self, path: str, **params) -> object:
        resp = self._client.get(path, params={k: v for k, v in params.items() if v is not None})
        resp.raise_for_status()
        return resp.json()

    def _get_all(self, path: str, **params) -> list[dict]:
        out: list[dict] = []
        offset = 0
        while True:
            page = self._get(path, Offset=offset, **params)
            if not isinstance(page, list):
                return out
            out.extend(page)
            if len(page) < 100:
                return out
            offset += len(page)

    def _covcat_map(self) -> dict[int, str]:
        if self._covcats is None:
            self._covcats = {}
            for row in self._get_all("/covcats"):
                cat = EBENEFIT_CATEGORY.get(row.get("EbenefitCat", ""))
                if cat:
                    self._covcats.setdefault(int(row["CovCatNum"]), cat)
        return self._covcats

    # -- reads -------------------------------------------------------------
    def list_upcoming_appointments(self, start: date, end: date) -> list[PmsAppointment]:
        out = []
        rows = self._get_all("/appointments", dateStart=start.isoformat(), dateEnd=end.isoformat(),
                             AptStatus="Scheduled")
        for row in rows:
            pat = self._get(f"/patients/{row['PatNum']}")
            procs = self._get_all("/procedurelogs", AptNum=row["AptNum"])
            when = datetime.fromisoformat(row["AptDateTime"]).replace(tzinfo=timezone.utc)
            out.append(PmsAppointment(
                pms_appointment_id=str(row["AptNum"]), pms_patient_id=str(row["PatNum"]),
                patient_first_name=pat.get("FName", ""), patient_last_name=pat.get("LName", ""),
                patient_dob=(pat.get("Birthdate") or "")[:10] or None,
                starts_at=when, provider=row.get("provAbbr"),
                is_new_patient=str(row.get("IsNewPatient", "false")).lower() == "true",
                procedures=[{"code": p.get("procCode"), "tooth": p.get("ToothNum") or None,
                             "fee": float(p.get("ProcFee") or 0)} for p in procs if p.get("procCode")],
            ))
        return out

    def get_patient_coverage(self, patient_id: str) -> list[PmsCoverage]:
        out = []
        for pp in self._get_all("/patplans", PatNum=patient_id):
            sub = self._get(f"/inssubs/{pp['InsSubNum']}")
            plan = self._get(f"/insplans/{sub['PlanNum']}")
            carrier = self._get(f"/carriers/{plan['CarrierNum']}")
            subscriber = self._get(f"/patients/{sub['Subscriber']}")
            out.append(PmsCoverage(
                pms_patplan_id=str(pp["PatPlanNum"]), pms_patient_id=str(pp["PatNum"]),
                pms_plan_id=str(plan["PlanNum"]), ordinal=int(pp.get("Ordinal") or 1),
                relationship=_RELATIONSHIP.get(pp.get("Relationship", "Self"), "other"),
                member_id=pp.get("PatID") or sub.get("SubscriberID"),
                subscriber_id=sub.get("SubscriberID"),
                subscriber_first_name=subscriber.get("FName"), subscriber_last_name=subscriber.get("LName"),
                subscriber_dob=(subscriber.get("Birthdate") or "")[:10] or None,
                effective_date=_date(sub.get("DateEffective")), termination_date=_date(sub.get("DateTerm")),
                payer_id=carrier.get("ElectID", ""), payer_name=carrier.get("CarrierName", ""),
                group_number=plan.get("GroupNum", ""), group_name=plan.get("GroupName") or None,
                plan_name=plan.get("GroupName") or None,
                benefit_year_start_month=int(plan.get("MonthRenew") or 1) or 1,
                pms_fee_schedule_id=str(plan["FeeSched"]) if plan.get("FeeSched") else None,
            ))
        return sorted(out, key=lambda c: c.ordinal)

    def get_plan_benefits(self, plan_id: str) -> dict[str, object]:
        return benefits_to_canonical(self._get_all("/benefits", PlanNum=plan_id), self._covcat_map())

    def get_fee_schedule(self, plan_id: str) -> PmsFeeSchedule | None:
        plan = self._get(f"/insplans/{plan_id}")
        sched = plan.get("FeeSched")
        if not sched:
            return None
        name = next((s.get("Description") for s in self._get_all("/feescheds")
                     if s.get("FeeSchedNum") == sched), str(sched))
        codes = {int(c["CodeNum"]): c["ProcCode"] for c in self._get_all("/procedurecodes")}
        fees = {codes[int(f["CodeNum"])]: float(f["Amount"])
                for f in self._get_all("/fees", FeeSched=sched) if int(f["CodeNum"]) in codes}
        return PmsFeeSchedule(str(sched), name, fees)

    def get_treatment_planned_procedures(self, patient_id: str) -> list[PmsPlannedProcedure]:
        return [
            PmsPlannedProcedure(str(p["ProcNum"]), str(p["PatNum"]), p.get("procCode", ""),
                                p.get("ToothNum") or None, float(p.get("ProcFee") or 0),
                                _date(p.get("DateTP")), bool(p.get("AptNum")))
            for p in self._get_all("/procedurelogs", PatNum=patient_id, ProcStatus="TP")
        ]

    def get_claims(self, start: date, end: date) -> list[dict]:
        out = []
        for c in self._get_all("/claims", SecDateTEdit=f"{start.isoformat()} 00:00:00"):
            dos = _date(c.get("DateService"))
            if dos is None or not (start <= dos <= end):
                continue
            out.append({
                "pms_claim_id": str(c["ClaimNum"]), "pms_patient_id": str(c["PatNum"]),
                "pms_plan_id": str(c.get("PlanNum")), "payer_id": "",
                "status": _CLAIM_STATUS.get(c.get("ClaimStatus", ""), "sent"),
                "date_of_service": dos, "date_sent": _date(c.get("DateSent")),
                "date_received": _date(c.get("DateReceived")),
                "claim_fee": float(c.get("ClaimFee") or 0), "insurance_paid": float(c.get("InsPayAmt") or 0),
                "procedures": [], "denial": None,
            })
        return out

    # -- writes (Phase 4, behind OD_WRITE_ENABLED) ---------------------------
    def write_benefits(self, plan_id: str, changes: list[BenefitChange]) -> dict:
        if not self.write_enabled:
            raise PmsWritesDisabled("OD_WRITE_ENABLED is false")
        existing = self._get_all("/benefits", PlanNum=plan_id)
        covcats = self._covcat_map()
        cat_to_num = {cat: num for num, cat in covcats.items()}
        written, skipped = [], []
        for change in changes:
            row = canonical_to_benefit(change, int(plan_id), cat_to_num)
            if row is None:
                skipped.append(change.field)  # no structured Open Dental equivalent yet
                continue
            match = next((b for b in existing if _same_benefit(b, row)), None)
            if match:
                self._client.put(f"/benefits/{match['BenefitNum']}", json=row).raise_for_status()
            else:
                self._client.post("/benefits", json=row).raise_for_status()
            written.append(change.field)
        return {"written": written, "skipped": skipped}

    def mark_verified(self, patient_plan_id: str, kind: str) -> dict:
        """PUT /insverifies. Shows up in Open Dental's Insurance Verification List
        and sets Benefits / Eligibility Last Verified."""
        if not self.write_enabled:
            raise PmsWritesDisabled("OD_WRITE_ENABLED is false")
        body = {
            "VerifyType": "InsuranceBenefit" if kind == "benefits" else "PatientEnrollment",
            "FKey": int(patient_plan_id),
            "DateLastVerified": date.today().isoformat(),
        }
        resp = self._client.put("/insverifies", json=body)
        resp.raise_for_status()
        return body


def benefits_to_canonical(rows: list[dict], covcats: dict[int, str]) -> dict[str, object]:
    """Open Dental Benefit rows -> canonical field paths (plan-level only)."""
    out: dict[str, object] = {}
    for b in rows:
        btype = b.get("BenefitType")
        cat = covcats.get(int(b.get("CovCatNum") or 0))
        level = b.get("CoverageLevel", "None")
        amount = float(b.get("MonetaryAmt") or -1)
        if btype == "CoInsurance" and cat and int(b.get("Percent", -1)) >= 0:
            out[f"coinsurance.{cat}"] = int(b["Percent"])
        elif btype == "Deductible" and amount >= 0 and not cat and not b.get("CodeNum"):
            who = "family" if level == "Family" else "individual"
            out[f"deductible.{who}.amount"] = amount
        elif (btype == "Limitations" and amount >= 0 and level != "Family"
              and b.get("TimePeriod") in ("CalendarYear", "ServiceYear")
              and not b.get("CodeNum") and not b.get("CodeGroupNum") and cat is None):
            out["annual_max.amount"] = amount
            out["benefit_period.type"] = "calendar_year" if b["TimePeriod"] == "CalendarYear" else "plan_year"
        elif btype == "Limitations" and amount >= 0 and cat == "ortho" and b.get("TimePeriod") == "Lifetime":
            out["ortho.lifetime_max"] = amount
        elif btype == "WaitingPeriod" and cat and b.get("QuantityQualifier") == "Months":
            out[f"waiting_period.{cat}"] = int(b.get("Quantity") or 0)
    return out


def canonical_to_benefit(change: BenefitChange, plan_num: int, cat_to_num: dict[str, int]) -> dict | None:
    head, _, tail = change.field.partition(".")
    base = {"PlanNum": plan_num, "CoverageLevel": "None"}
    if head == "coinsurance" and tail in cat_to_num:
        return {**base, "BenefitType": "CoInsurance", "CovCatNum": cat_to_num[tail],
                "Percent": int(change.value), "TimePeriod": "CalendarYear"}
    if change.field == "deductible.individual.amount":
        return {**base, "BenefitType": "Deductible", "CoverageLevel": "Individual",
                "MonetaryAmt": float(change.value), "TimePeriod": "CalendarYear"}
    if change.field == "deductible.family.amount":
        return {**base, "BenefitType": "Deductible", "CoverageLevel": "Family",
                "MonetaryAmt": float(change.value), "TimePeriod": "CalendarYear"}
    if change.field == "annual_max.amount":
        return {**base, "BenefitType": "Limitations", "CoverageLevel": "Individual",
                "MonetaryAmt": float(change.value), "TimePeriod": "CalendarYear"}
    if head == "waiting_period" and tail in cat_to_num:
        return {**base, "BenefitType": "WaitingPeriod", "CovCatNum": cat_to_num[tail],
                "QuantityQualifier": "Months", "Quantity": int(change.value)}
    return None  # TODO(phase4): frequencies (CodeGroupNum), age limits, plan notes


def _same_benefit(existing: dict, new: dict) -> bool:
    return (existing.get("BenefitType") == new.get("BenefitType")
            and int(existing.get("CovCatNum") or 0) == int(new.get("CovCatNum") or 0)
            and existing.get("CoverageLevel") == new.get("CoverageLevel")
            and not existing.get("CodeNum") and not existing.get("CodeGroupNum"))
