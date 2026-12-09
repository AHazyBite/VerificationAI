"""CsvImportPMS: reads CSV exports from Open Dental (user queries / reports).

Expected files in CSV_IMPORT_DIR (headers are case-insensitive):
  appointments.csv  AptNum,PatNum,FName,LName,Birthdate,AptDateTime,ProvAbbr,IsNewPatient,ProcCodes
                    (ProcCodes: "D0120;D1110;D2740#30" - optional #tooth)
  coverage.csv      PatPlanNum,PatNum,PlanNum,Ordinal,Relationship,SubscriberID,MemberID,
                    SubFName,SubLName,SubBirthdate,DateEffective,DateTerm,ElectID,CarrierName,
                    GroupNum,GroupName,PlanName,MonthRenew,FeeSched
  benefits.csv      PlanNum,Field,Value          (canonical field path, JSON value)
  fees.csv          FeeSched,FeeSchedName,ProcCode,Amount
  procedures.csv    ProcNum,PatNum,ProcCode,ToothNum,ProcFee,DateTP,AptNum
  claims.csv        ClaimNum,PatNum,PlanNum,ElectID,ClaimStatus,DateService,DateSent,DateReceived,
                    ClaimFee,InsPayAmt,ProcCode

This adapter is read-only: CSV files cannot be written back to Open Dental.
"""
from __future__ import annotations

import csv
import json
from datetime import date, datetime, timezone
from pathlib import Path

from app.adapters.pms.base import (
    BenefitChange, PmsAppointment, PmsCoverage, PmsFeeSchedule, PmsPlannedProcedure,
    PmsWritesDisabled,
)

_REL = {"self": "self", "spouse": "spouse", "child": "child"}
_CLAIM_STATUS = {"U": "unsent", "H": "unsent", "W": "unsent", "S": "sent", "R": "received", "I": "received"}


def _d(value: str | None) -> date | None:
    value = (value or "").strip()
    if not value or value.startswith("0001"):
        return None
    return date.fromisoformat(value[:10])


class CsvImportPMS:
    name = "csv"

    def __init__(self, directory: str):
        self.dir = Path(directory)

    def _rows(self, filename: str) -> list[dict[str, str]]:
        path = self.dir / filename
        if not path.is_file():
            return []
        with path.open(newline="", encoding="utf-8-sig") as fh:
            return [{(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
                    for row in csv.DictReader(fh)]

    def list_upcoming_appointments(self, start: date, end: date) -> list[PmsAppointment]:
        out = []
        for r in self._rows("appointments.csv"):
            when = datetime.fromisoformat(r["aptdatetime"])
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if not (start <= when.date() <= end):
                continue
            procs = []
            for item in filter(None, r.get("proccodes", "").split(";")):
                code, _, tooth = item.partition("#")
                procs.append({"code": code.strip().upper(), "tooth": tooth or None, "fee": None})
            out.append(PmsAppointment(
                pms_appointment_id=r["aptnum"], pms_patient_id=r["patnum"],
                patient_first_name=r.get("fname", ""), patient_last_name=r.get("lname", ""),
                patient_dob=r.get("birthdate") or None, starts_at=when,
                provider=r.get("provabbr") or None,
                is_new_patient=r.get("isnewpatient", "").lower() in ("1", "true", "x"),
                procedures=procs,
            ))
        return out

    def get_patient_coverage(self, patient_id: str) -> list[PmsCoverage]:
        out = []
        for r in self._rows("coverage.csv"):
            if r["patnum"] != patient_id:
                continue
            out.append(PmsCoverage(
                pms_patplan_id=r["patplannum"], pms_patient_id=r["patnum"], pms_plan_id=r["plannum"],
                ordinal=int(r.get("ordinal") or 1),
                relationship=_REL.get(r.get("relationship", "self").lower(), "other"),
                member_id=r.get("memberid") or r.get("subscriberid") or None,
                subscriber_id=r.get("subscriberid") or None,
                subscriber_first_name=r.get("subfname") or None,
                subscriber_last_name=r.get("sublname") or None,
                subscriber_dob=r.get("subbirthdate") or None,
                effective_date=_d(r.get("dateeffective")), termination_date=_d(r.get("dateterm")),
                payer_id=r.get("electid", ""), payer_name=r.get("carriername", ""),
                group_number=r.get("groupnum", ""), group_name=r.get("groupname") or None,
                plan_name=r.get("planname") or None,
                benefit_year_start_month=int(r.get("monthrenew") or 1) or 1,
                pms_fee_schedule_id=r.get("feesched") or None,
            ))
        return sorted(out, key=lambda c: c.ordinal)

    def get_plan_benefits(self, plan_id: str) -> dict[str, object]:
        out: dict[str, object] = {}
        for r in self._rows("benefits.csv"):
            if r["plannum"] == plan_id:
                try:
                    out[r["field"]] = json.loads(r["value"])
                except json.JSONDecodeError:
                    out[r["field"]] = r["value"]
        return out

    def get_fee_schedule(self, plan_id: str) -> PmsFeeSchedule | None:
        sched = next((r.get("feesched") for r in self._rows("coverage.csv") if r["plannum"] == plan_id), None)
        if not sched:
            return None
        rows = [r for r in self._rows("fees.csv") if r["feesched"] == sched]
        if not rows:
            return None
        return PmsFeeSchedule(sched, rows[0].get("feeschedname") or sched,
                              {r["proccode"].upper(): float(r["amount"]) for r in rows})

    def get_treatment_planned_procedures(self, patient_id: str) -> list[PmsPlannedProcedure]:
        return [
            PmsPlannedProcedure(r["procnum"], r["patnum"], r["proccode"].upper(), r.get("toothnum") or None,
                                float(r.get("procfee") or 0), _d(r.get("datetp")),
                                bool(r.get("aptnum") and r.get("aptnum") != "0"))
            for r in self._rows("procedures.csv") if r["patnum"] == patient_id
        ]

    def get_claims(self, start: date, end: date) -> list[dict]:
        out = []
        for r in self._rows("claims.csv"):
            dos = _d(r.get("dateservice"))
            if dos is None or not (start <= dos <= end):
                continue
            fee = float(r.get("claimfee") or 0)
            paid = float(r.get("inspayamt") or 0)
            out.append({
                "pms_claim_id": r["claimnum"], "pms_patient_id": r["patnum"], "pms_plan_id": r.get("plannum"),
                "payer_id": r.get("electid", ""), "status": _CLAIM_STATUS.get(r.get("claimstatus", ""), "sent"),
                "date_of_service": dos, "date_sent": _d(r.get("datesent")), "date_received": _d(r.get("datereceived")),
                "claim_fee": fee, "insurance_paid": paid,
                "procedures": [{"cdt_code": r.get("proccode", "").upper(), "tooth": None, "fee": fee,
                                "insurance_paid": paid, "status": "pending"}] if r.get("proccode") else [],
                "denial": None,
            })
        return out

    def write_benefits(self, plan_id: str, changes: list[BenefitChange]) -> dict:
        raise PmsWritesDisabled("CSV import is read-only")

    def mark_verified(self, patient_plan_id: str, kind: str) -> dict:
        raise PmsWritesDisabled("CSV import is read-only")
