"""End to end on the seeded synthetic practice: nightly job, exceptions queue,
gap fill, plan cache, diff view, approval, PDF, write-back, refresh."""
from pathlib import Path

from sqlalchemy import select

from app.breakdown import BenefitBreakdown
from app.models import (
    BenefitBreakdown as BreakdownRow, Estimate, Flag, GapFillTask, PlanCacheEntry, PmsWrite,
    PreauthTask, RawResponse, VerificationRun,
)
from tests.conftest import run_for

FIX = Path(__file__).resolve().parents[1] / "app" / "fixtures" / "extraction"


def flags_for(db, run) -> dict[str, str]:
    return {f.code: f.severity for f in db.scalars(select(Flag).where(Flag.run_id == run.id))}


def breakdown(db, run) -> BenefitBreakdown:
    return BenefitBreakdown.from_json(db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run.id)).one().data)


def test_seed_has_30_patients_across_at_least_6_payers(seeded):
    from app.models import Appointment, Claim, Denial, FeeSchedule, InsurancePlan, Patient, TreatmentPlannedProcedure

    count = lambda model: len(seeded.scalars(select(model)).all())  # noqa: E731
    assert count(Patient) == 30
    assert len({p.payer_id for p in seeded.scalars(select(InsurancePlan))}) >= 6
    assert count(Appointment) == 29 and count(FeeSchedule) >= 6
    assert count(TreatmentPlannedProcedure) > 30 and count(Claim) == 20 and count(Denial) > 0


def test_nightly_covers_appointments_7_to_10_days_out(nightly):
    runs = nightly.scalars(select(VerificationRun)).all()
    assert len(runs) == 24
    assert {r.kind for r in runs} == {"primary"}
    assert {r.status for r in runs} == {"needs_review", "ready_to_approve"}
    assert len(nightly.scalars(select(RawResponse)).all()) == 24          # every response stored
    assert all(r.sources_received_at for r in runs)


def test_nightly_is_idempotent(nightly):
    from app.cli import cmd_run_nightly

    cmd_run_nightly(None)
    assert len(nightly.scalars(select(VerificationRun)).all()) == 24


def test_each_seeded_scenario_is_caught(nightly):
    db = nightly
    assert flags_for(db, run_for(db, "Farnsworth-Okoye")) == {"coverage_inactive": "block"}
    assert flags_for(db, run_for(db, "Nakagawa"))["eligibility_unavailable"] == "block"      # payer error
    assert flags_for(db, run_for(db, "Dlamini"))["eligibility_unavailable"] == "block"       # timeout
    assert flags_for(db, run_for(db, "Pruitt-Lindqvist"))["frequency_exceeded"] == "warn"
    assert flags_for(db, run_for(db, "Whitlock"))["preauth_required"] == "warn"
    assert flags_for(db, run_for(db, "Papadakis"))["max_exceeded"] == "warn"
    assert flags_for(db, run_for(db, "Underhill-Nwosu"))["inconsistent_data"] == "warn"
    assert flags_for(db, run_for(db, "Quintanilla"))["differs_from_pms"] == "info"
    cob = db.scalars(select(VerificationRun).join(VerificationRun.patient).where(
        VerificationRun.patient.has(first_name="Rosalind"))).one()
    assert flags_for(db, cob)["cob"] == "info"
    # partial data: a gap-fill task listing exactly the missing required fields
    partial = db.scalars(select(GapFillTask).where(GapFillTask.run_id == run_for(db, "Castellanos").id)).one()
    assert partial.payer_name == "Guardian"
    assert set(partial.missing_fields) == {"annual_max.remaining", "deductible.individual.remaining", "coinsurance.basic",
                                           "coinsurance.diagnostic", "waiting_period.basic", "downgrade.posterior_composite"}
    assert db.scalars(select(PreauthTask)).all()


def test_clean_runs_are_ready_and_have_estimates(nightly):
    run = run_for(nightly, "Brockhurst")
    assert run.status == "ready_to_approve"
    est = nightly.scalars(select(Estimate).where(Estimate.run_id == run.id)).one()
    assert est.complete and float(est.patient_total) == 0.0
    assert not nightly.scalars(select(GapFillTask).where(GapFillTask.run_id == run.id)).all()


def test_only_missing_required_fields_create_gap_fill(nightly):
    # A cleaning needs no waiting period, downgrade or missing tooth data.
    row = nightly.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run_for(nightly, "Brockhurst").id)).one()
    assert not any(f.startswith(("waiting_period", "downgrade", "missing_tooth")) for f in row.required_fields)
    crown = nightly.scalars(select(BreakdownRow).where(BreakdownRow.run_id == run_for(nightly, "Whitlock").id)).one()
    assert "waiting_period.major" in crown.required_fields and "downgrade.porcelain_crown_molar" in crown.required_fields


def test_unknown_values_are_never_invented(nightly):
    bd = breakdown(nightly, run_for(nightly, "Castellanos"))
    assert not bd.has("annual_max.remaining") and not bd.has("coinsurance.basic")
    timeout = breakdown(nightly, run_for(nightly, "Dlamini"))
    assert not timeout.has("eligibility.status")


def test_gap_fill_from_trellis_paste_then_waiting_period_and_missing_tooth_flags(nightly, coordinator):
    db = nightly
    waiting, bridge = run_for(db, "Abernathy"), run_for(db, "Okafor-Reyes")
    assert "waiting_period" not in flags_for(db, waiting)
    resp = coordinator.post(f"/api/runs/{waiting.id}/gap-fill/paste",
                            json={"input_type": "trellis", "text": (FIX / "trellis_cigna.txt").read_text()})
    assert resp.status_code == 200, resp.text
    assert set(resp.json()["filled"]) == {"waiting_period.major", "downgrade.porcelain_crown_molar"}
    assert resp.json()["still_missing"] == []
    db.expire_all()
    assert flags_for(db, waiting)["waiting_period"] == "warn"
    bd = breakdown(db, waiting)
    fv = bd.fields["waiting_period.major"]
    assert (fv.value, fv.source, fv.confidence) == (12, "document_extraction:trellis", 0.95)
    assert fv.snippet_id is not None
    snippet = coordinator.get(f"/api/snippets/{fv.snippet_id}").json()
    assert snippet["text"] == "Waiting Periods: Major (Crowns): 12 months"
    task = db.scalars(select(GapFillTask).where(GapFillTask.run_id == waiting.id)).one()
    assert task.status == "done"
    # estimate now treats the crown as not payable during the waiting period
    est = db.scalars(select(Estimate).where(Estimate.run_id == waiting.id)).one()
    assert float(est.insurance_total) == 0.0

    # Plan cache: one paste serves the other patients on the same plan.
    other = breakdown(db, bridge)
    fv = other.fields["waiting_period.prosthodontics"]
    assert (fv.value, fv.source, fv.origin) == (12, "plan_cache", "document_extraction:trellis")
    assert flags_for(db, bridge)["missing_tooth_clause"] == "warn"
    assert db.scalars(select(GapFillTask).where(GapFillTask.run_id == bridge.id)).one().status == "done"
    entry = db.scalars(select(PlanCacheEntry).where(PlanCacheEntry.group_number == "3344556")).one()
    assert entry.fields["waiting_period.major"]["value"] == 12


def test_extraction_never_overwrites_values_from_the_271(nightly, coordinator):
    db = nightly
    run = run_for(db, "Abernathy")
    before = breakdown(db, run).fields["coinsurance.major"]
    doctored = (FIX / "trellis_cigna.txt").read_text().replace("Major (Crowns): 50%", "Major (Crowns): 10%")
    resp = coordinator.post(f"/api/runs/{run.id}/gap-fill/paste", json={"input_type": "trellis", "text": doctored}).json()
    assert "coinsurance.major" not in resp["filled"] + resp["also_captured"]
    assert "waiting_period.endo" in resp["also_captured"]
    db.expire_all()
    after = breakdown(db, run).fields["coinsurance.major"]
    assert (after.value, after.source) == (before.value, before.source) == (50, "edi_271:stedi")


def test_pdf_upload_gap_fill_and_downgrade_flag(nightly, coordinator):
    db = nightly
    run = run_for(db, "Zielinski")
    with (FIX / "benefits_delta.pdf").open("rb") as fh:
        resp = coordinator.post(f"/api/runs/{run.id}/gap-fill/upload", data={"input_type": "pdf"},
                                files={"file": ("benefits.pdf", fh, "application/pdf")})
    assert resp.status_code == 200, resp.text
    db.expire_all()
    assert flags_for(db, run)["downgrade"] == "warn"
    assert breakdown(db, run).fields["downgrade.posterior_composite"].source == "document_extraction:pdf"
    lines = db.scalars(select(Estimate).where(Estimate.run_id == run.id)).one().lines
    assert lines[0]["paid_as"] == "D2150"


def test_dismissing_a_gap_task_leaves_fields_unknown(nightly, coordinator):
    db = nightly
    run = run_for(db, "Vanterpool")
    task = db.scalars(select(GapFillTask).where(GapFillTask.run_id == run.id)).one()
    assert coordinator.post(f"/api/runs/{run.id}/approve", json={}).status_code == 409     # must resolve first
    assert coordinator.post(f"/api/gap-tasks/{task.id}/dismiss").status_code == 200
    db.expire_all()
    assert not breakdown(db, run).has("frequency.prophy")
    assert db.get(VerificationRun, run.id).status == "ready_to_approve"


def test_manual_edit_sets_source_manual_and_is_audited(nightly, coordinator):
    from app.models import AuditLog

    db = nightly
    run = run_for(db, "Vanterpool")
    resp = coordinator.post(f"/api/runs/{run.id}/fields", json={
        "path": "frequency.prophy", "value": {"count": 1, "period": "months", "months": 6}})
    assert resp.status_code == 200, resp.text
    db.expire_all()
    fv = breakdown(db, run).fields["frequency.prophy"]
    assert fv.source == "manual" and fv.confidence == 1.0
    row = db.scalars(select(AuditLog).where(AuditLog.action == "edit", AuditLog.entity_id == run.id)
                     .order_by(AuditLog.id.desc())).first()
    assert row.detail["field"] == "frequency.prophy" and row.detail["source"] == "manual"
    assert coordinator.post(f"/api/runs/{run.id}/fields", json={"path": "coinsurance.basic", "value": 140}).status_code == 422
    assert coordinator.post(f"/api/runs/{run.id}/fields", json={"path": "made.up", "value": 1}).status_code == 422


def test_diff_view_and_approval_write_only_checked_fields(nightly, coordinator):
    db = nightly
    run = run_for(db, "Quintanilla")
    detail = coordinator.get(f"/api/runs/{run.id}").json()
    diff = {row["path"]: row for row in detail["diff"]}
    assert diff["coinsurance.basic"]["pms_value"] == 70 and diff["coinsurance.basic"]["new_value"] == 80
    assert diff["coinsurance.basic"]["source"] == "edi_271:stedi" and diff["coinsurance.basic"]["differs"]
    assert diff["annual_max.amount"]["pms_value"] == 1250 and diff["annual_max.amount"]["default_checked"]
    assert not diff["coinsurance.major"]["differs"]
    assert "annual_max.remaining" not in diff          # patient-specific values are not plan benefits

    resp = coordinator.post(f"/api/runs/{run.id}/approve", json={"checked_fields": ["coinsurance.basic", "annual_max.remaining"]})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"run_id": run.id, "checked_fields": ["coinsurance.basic"], "written_to_pms": True}
    db.expire_all()
    run = db.get(VerificationRun, run.id)
    assert run.status == "approved" and run.approved_at and Path(run.pdf_path).read_bytes()[:5] == b"%PDF-"
    writes = db.scalars(select(PmsWrite).where(PmsWrite.run_id == run.id).order_by(PmsWrite.id)).all()
    assert [w.kind for w in writes] == ["write_benefits", "mark_verified", "mark_verified"]
    assert writes[0].payload["changes"] == {"coinsurance.basic": 80}          # annual max was not checked
    assert writes[1].payload["result"]["VerifyType"] == "InsuranceBenefit"
    assert writes[2].payload["result"]["VerifyType"] == "PatientEnrollment"
    # MockPMS now reports the written value and still the old unchecked one.
    from app.adapters.factory import get_pms
    current = get_pms().get_plan_benefits("PLN-DELTA-A")
    assert current["coinsurance.basic"] == 80 and current["annual_max.amount"] == 1250
    assert coordinator.post(f"/api/runs/{run.id}/approve", json={}).status_code == 409    # already approved


def test_nothing_is_written_while_the_write_flag_is_off(nightly, coordinator, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "od_write_enabled", False)
    run = run_for(nightly, "Brockhurst")
    resp = coordinator.post(f"/api/runs/{run.id}/approve", json={})
    assert resp.json()["written_to_pms"] is False
    assert nightly.scalars(select(PmsWrite)).all() == []


def test_nothing_is_written_without_approval(nightly):
    assert nightly.scalars(select(PmsWrite)).all() == []


def test_bulk_approve_only_takes_clean_runs(nightly, coordinator):
    db = nightly
    queue = coordinator.get("/api/queue").json()
    ready = [r["run_id"] for r in queue["ready"]]
    exception = queue["exceptions"][0]["run_id"]
    assert len(ready) == 9 and len(queue["exceptions"]) == 15
    resp = coordinator.post("/api/runs/bulk-approve", json={"run_ids": ready + [exception]}).json()
    assert sorted(resp["approved"]) == sorted(ready) and resp["skipped"] == [exception]
    after = coordinator.get("/api/queue").json()
    assert after["ready"] == [] and len(after["exceptions"]) == 15


def test_queue_shows_only_exceptions(nightly, coordinator):
    queue = coordinator.get("/api/queue").json()
    for item in queue["exceptions"]:
        assert item["worst_severity"] in ("block", "warn") or item["gap_fill"] or item["open_preauth"]
    for item in queue["ready"]:
        assert item["worst_severity"] in (None, "info") and not item["gap_fill"]
    assert queue["preauth_open"]


def test_refresh_updates_patient_specific_fields_only(nightly):
    from app.cli import cmd_run_refresh, cmd_run_nightly
    from app.core.config import get_settings

    db = nightly
    settings = get_settings()
    # Bring tomorrow's patients into a primary run first, then refresh them.
    old = (settings.primary_days_min, settings.primary_days_max)
    settings.primary_days_min, settings.primary_days_max = 1, 1
    try:
        cmd_run_nightly(None)
    finally:
        settings.primary_days_min, settings.primary_days_max = old
    first = run_for(db, "Balasubramanian")
    row = db.scalars(select(BreakdownRow).where(BreakdownRow.run_id == first.id)).one()
    data = dict(row.data)
    data["fields"] = {**data["fields"], "coinsurance.basic": {**data["fields"]["coinsurance.basic"], "value": 65, "source": "manual"}}
    row.data = data
    db.commit()
    cmd_run_refresh(None)
    db.expire_all()
    second = run_for(db, "Balasubramanian")
    assert second.id != first.id and second.kind == "refresh"
    bd = breakdown(db, second)
    assert bd.fields["coinsurance.basic"].value == 65 and bd.fields["coinsurance.basic"].source == "manual"
    assert bd.fields["annual_max.remaining"].source == "edi_271:stedi"       # fetched fresh
    assert bd.fields["eligibility.status"].value == "active"


def test_on_demand_verification_for_same_day_patient(seeded, front_desk):
    from app.models import Patient

    patient = seeded.scalars(select(Patient).where(Patient.last_name == "Fitzgerald-Moreno")).one()
    resp = front_desk.post(f"/api/patients/{patient.id}/verify", json={})
    assert resp.status_code == 200, resp.text
    run = seeded.get(VerificationRun, resp.json()["run_id"])
    assert run.kind == "on_demand" and run.appointment_id is not None
    again = front_desk.post(f"/api/patients/{patient.id}/verify", json={}).json()
    seeded.expire_all()
    assert seeded.get(VerificationRun, run.id).status == "superseded" and again["run_id"] != run.id


def test_fallback_source_is_used_when_primary_fails(seeded):
    """Primary times out, the Open Dental stored 271 answers."""
    from app.adapters.eligibility.base import RawEligibilityResponse
    from app.adapters.eligibility.mock import load_fixture
    from app.adapters.factory import get_pms
    from app.core.config import get_settings
    from app.models import Appointment, Patient
    from app.services.verification import create_run, execute_run, primary_coverage

    class Down:
        source_name = "edi_271:stedi"
        def check_eligibility(self, request):
            return RawEligibilityResponse(self.source_name, "timeout")

    class Stored:
        source_name = "edi_271:opendental"
        def check_eligibility(self, request):
            return RawEligibilityResponse(self.source_name, "ok", load_fixture("active"), raw_text="ISA*...~")

    db = seeded
    patient = db.scalars(select(Patient).where(Patient.last_name == "Brockhurst")).one()
    appt = db.scalars(select(Appointment).where(Appointment.patient_id == patient.id)).one()
    run = create_run(db, patient.practice_id, patient.id, primary_coverage(db, patient.id).id, appt.id, "primary")
    execute_run(db, run, get_pms(), [Down(), Stored()], get_settings())
    db.commit()
    raws = db.scalars(select(RawResponse).where(RawResponse.run_id == run.id).order_by(RawResponse.id)).all()
    assert [(r.source, r.outcome) for r in raws] == [("edi_271:stedi", "timeout"), ("edi_271:opendental", "ok")]
    assert raws[1].raw_text == "ISA*...~"
    assert breakdown(db, run).fields["eligibility.status"].source == "edi_271:opendental"


def test_retryable_failure_asks_the_job_to_retry(seeded):
    from app.adapters.eligibility.mock import MockEligibility
    from app.adapters.factory import get_pms
    from app.core.config import get_settings
    from app.models import Appointment, Patient
    from app.services.verification import create_run, execute_run, primary_coverage

    db = seeded
    patient = db.scalars(select(Patient).where(Patient.last_name == "Dlamini")).one()      # mock times out
    appt = db.scalars(select(Appointment).where(Appointment.patient_id == patient.id)).one()
    run = create_run(db, patient.practice_id, patient.id, primary_coverage(db, patient.id).id, appt.id, "primary")
    assert execute_run(db, run, get_pms(), [MockEligibility()], get_settings(), final_attempt=False) == "retry"
    assert run.status == "queued"
    assert execute_run(db, run, get_pms(), [MockEligibility()], get_settings(), final_attempt=True) == "needs_review"
