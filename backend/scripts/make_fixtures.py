"""Generate the synthetic gap-fill fixtures (Trellis paste, portal paste, PDF)
and the CSV import fixtures from the seed world. All data is invented.

    python scripts/make_fixtures.py
"""
from __future__ import annotations

import csv
import json
from datetime import date, timedelta
from pathlib import Path

from app import seed_data as sd
from app.adapters.pms.mock import MockPMS

ROOT = Path(__file__).resolve().parents[1] / "app" / "fixtures"
CAT = {"diagnostic": "Diagnostic", "preventive": "Preventive", "basic": "Basic Restorative", "endo": "Endodontics",
       "perio": "Periodontics", "oral_surgery": "Oral Surgery", "major": "Major (Crowns)",
       "prosthodontics": "Prosthodontics", "ortho": "Orthodontics"}
GROUP = {"exam": "Exams (D0120)", "prophy": "Prophylaxis (D1110)", "bitewings": "Bitewings (D0274)",
         "fmx_pano": "Full mouth x-rays (D0210)", "fluoride": "Fluoride (D1206)", "sealant": "Sealants (D1351)",
         "perio_maintenance": "Perio maintenance (D4910)", "srp": "Scaling and root planing (D4341)",
         "crown": "Crowns (D2740)", "denture": "Dentures (D5110)", "bridge": "Bridges (D6240)"}


def freq_text(rule: dict) -> str:
    text = (f"{rule['count']} per {rule['months']} months" if rule["period"] == "months"
            else f"{rule['count']} per calendar year")
    if rule.get("age_max"):
        text += f" through age {rule['age_max']}"
    return text


def wait_text(months: int) -> str:
    return "None" if not months else f"{months} months"


def patient_for(plan_key: str) -> sd.SeedPatient:
    return next(p for p in sd.PATIENTS if p.plan == plan_key)


def trellis(plan: sd.SeedPlan) -> str:
    p = patient_for(plan.key)
    lines = [
        "Vyne Trellis - ClearCoverage Benefit Breakdown (SYNTHETIC FIXTURE)",
        f"Patient: {p.first} {p.last}",
        f"DOB: {date.fromisoformat(p.dob).strftime('%m/%d/%Y')}",
        f"Member ID: {p.member_id}",
        "Address: 412 Fixture Lane, Leesburg, VA 20175",
        "Phone: (571) 555-0142",
        f"Carrier: {sd.PAYERS[plan.payer_id]}",
        f"Group Number: {plan.group_number}",
        "",
        "Plan Maximums",
        f"Annual Maximum: ${plan.annual_max:,.2f}",
        f"Individual Deductible: ${plan.deductible:,.2f}",
        f"Family Deductible: ${plan.family_deductible:,.2f}",
        "",
        "Coinsurance (Plan Pays)",
    ]
    lines += [f"{CAT[c]}: {pct}%" for c, pct in plan.coinsurance.items()]
    lines += ["", "Waiting Periods"]
    lines += [f"{CAT[c]}: {wait_text(plan.waiting.get(c, 0))}" for c in
              ("basic", "endo", "perio", "oral_surgery", "major", "prosthodontics")]
    lines += ["", "Frequencies and Limitations"]
    lines += [f"{GROUP[g]}: {freq_text(r)}" for g, r in plan.frequency.items()]
    lines += [
        "", "Plan Provisions",
        f"Missing Tooth Clause: {'Yes' if plan.missing_tooth_clause else 'No'}",
        f"Downgrade posterior composites to amalgam: {'Yes' if plan.downgrade_composite else 'No'}",
        f"Downgrade porcelain crowns on molars: {'Yes' if plan.downgrade_crown else 'No'}",
        "Pre-Authorization Required: " + (", ".join(CAT[c] for c in plan.preauth_categories) or "None"),
    ]
    return "\n".join(lines) + "\n"


def portal(plan: sd.SeedPlan) -> str:
    p = patient_for(plan.key)
    rows = [
        f"{sd.PAYERS[plan.payer_id]} Provider Portal    Benefits Summary (SYNTHETIC FIXTURE)",
        f"Member Name: {p.last}, {p.first}    Date of Birth: {date.fromisoformat(p.dob).strftime('%m/%d/%Y')}",
        f"Subscriber ID: {p.subscriber_id}    Group #: {plan.group_number}",
        "",
        "Benefit Percentages - Covered At",
    ]
    rows += [f"{CAT[c]}\t{pct}%" for c, pct in plan.coinsurance.items()]
    rows += ["", "Waiting Period"]
    rows += [f"{CAT[c]}\t{wait_text(plan.waiting.get(c, 0))}" for c in
             ("basic", "endo", "perio", "oral_surgery", "major", "prosthodontics")]
    rows += ["", "Frequency Limitations"]
    rows += [f"{GROUP[g]}\t{freq_text(r)}" for g, r in plan.frequency.items()]
    rows += [
        "", "Additional Provisions",
        f"Missing Tooth Clause\t{'Applies' if plan.missing_tooth_clause else 'Does not apply'}",
        f"Alternate Benefit - posterior composite paid as amalgam\t{'Yes' if plan.downgrade_composite else 'No'}",
        f"Alternate Benefit - porcelain crown on molar paid as metal\t{'Yes' if plan.downgrade_crown else 'No'}",
        "Predetermination Required\t" + (", ".join(CAT[c] for c in plan.preauth_categories) or "Not required"),
    ]
    return "\n".join(rows) + "\n"


def pdf(plan: sd.SeedPlan, path: Path) -> None:
    from app.services.pdf import html_to_pdf

    body = "".join(f"<p>{line or '&nbsp;'}</p>" for line in trellis(plan).replace(
        "Vyne Trellis - ClearCoverage Benefit Breakdown", f"{sd.PAYERS[plan.payer_id]} Explanation of Plan Benefits").splitlines())
    html = f"<html><body style='font-family:Helvetica;font-size:10pt'><style>p{{margin:2pt 0}}</style>{body}</body></html>"
    path.write_bytes(html_to_pdf(html))


def csv_export(today: date) -> None:
    out = ROOT / "csv"
    out.mkdir(parents=True, exist_ok=True)
    pms = MockPMS(today=today)
    appts = pms.list_upcoming_appointments(today, today + timedelta(days=30))

    def write(name: str, header: list[str], rows: list[list]) -> None:
        with (out / name).open("w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)

    write("appointments.csv", ["AptNum", "PatNum", "FName", "LName", "Birthdate", "AptDateTime", "ProvAbbr", "IsNewPatient", "ProcCodes"],
          [[a.pms_appointment_id, a.pms_patient_id, a.patient_first_name, a.patient_last_name, a.patient_dob,
            a.starts_at.replace(tzinfo=None).isoformat(sep=" "), a.provider, "X" if a.is_new_patient else "",
            ";".join(p["code"] + (f"#{p['tooth']}" if p["tooth"] else "") for p in a.procedures)] for a in appts[:8]])
    cov_rows, ben_rows, fee_rows, proc_rows, seen_plans, seen_fs = [], [], [], [], set(), set()
    for a in appts[:8]:
        for c in pms.get_patient_coverage(a.pms_patient_id):
            cov_rows.append([c.pms_patplan_id, c.pms_patient_id, c.pms_plan_id, c.ordinal, c.relationship.capitalize(),
                             c.subscriber_id, c.member_id, c.subscriber_first_name, c.subscriber_last_name, c.subscriber_dob,
                             c.effective_date or "", c.termination_date or "", c.payer_id, c.payer_name, c.group_number,
                             c.group_name, c.plan_name, c.benefit_year_start_month, c.pms_fee_schedule_id])
            if c.pms_plan_id not in seen_plans:
                seen_plans.add(c.pms_plan_id)
                ben_rows += [[c.pms_plan_id, f, json.dumps(v)] for f, v in pms.get_plan_benefits(c.pms_plan_id).items()]
            if c.pms_fee_schedule_id not in seen_fs:
                seen_fs.add(c.pms_fee_schedule_id)
                fs = pms.get_fee_schedule(c.pms_plan_id)
                fee_rows += [[fs.pms_fee_schedule_id, fs.name, code, amt] for code, amt in fs.fees.items()]
        proc_rows += [[t.pms_proc_id, t.pms_patient_id, t.cdt_code, t.tooth or "", t.fee, t.date_planned,
                       a.pms_appointment_id if t.is_scheduled else 0]
                      for t in pms.get_treatment_planned_procedures(a.pms_patient_id)]
    write("coverage.csv", ["PatPlanNum", "PatNum", "PlanNum", "Ordinal", "Relationship", "SubscriberID", "MemberID", "SubFName",
                           "SubLName", "SubBirthdate", "DateEffective", "DateTerm", "ElectID", "CarrierName", "GroupNum",
                           "GroupName", "PlanName", "MonthRenew", "FeeSched"], cov_rows)
    write("benefits.csv", ["PlanNum", "Field", "Value"], ben_rows)
    write("fees.csv", ["FeeSched", "FeeSchedName", "ProcCode", "Amount"], fee_rows)
    write("procedures.csv", ["ProcNum", "PatNum", "ProcCode", "ToothNum", "ProcFee", "DateTP", "AptNum"], proc_rows)
    write("claims.csv", ["ClaimNum", "PatNum", "PlanNum", "ElectID", "ClaimStatus", "DateService", "DateSent", "DateReceived",
                         "ClaimFee", "InsPayAmt", "ProcCode"],
          [[c["pms_claim_id"], c["pms_patient_id"], c["pms_plan_id"], c["payer_id"], "R", c["date_of_service"], c["date_sent"],
            c["date_received"], c["claim_fee"], c["insurance_paid"], c["procedures"][0]["cdt_code"]]
           for c in sd.claims(today)[:6]])


def main() -> None:
    out = ROOT / "extraction"
    out.mkdir(parents=True, exist_ok=True)
    (out / "trellis_cigna.txt").write_text(trellis(sd.PLANS["CIGNA-A"]))
    (out / "trellis_guardian.txt").write_text(trellis(sd.PLANS["GUARDIAN-A"]))
    (out / "portal_aetna.txt").write_text(portal(sd.PLANS["AETNA-A"]))
    (out / "portal_metlife.txt").write_text(portal(sd.PLANS["METLIFE-A"]))
    (out / "portal_uhc.txt").write_text(portal(sd.PLANS["UHC-A"]))
    pdf(sd.PLANS["DELTA-A"], out / "benefits_delta.pdf")
    pdf(sd.PLANS["ANTHEM-A"], out / "benefits_anthem.pdf")
    csv_export(date(2026, 12, 9))
    print("fixtures written to", ROOT)


if __name__ == "__main__":
    main()
