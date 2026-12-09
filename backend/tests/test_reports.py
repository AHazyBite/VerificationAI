"""Recall list, pre-auth tracker, huddle sheet, year-end list, metrics, scorecard."""
from datetime import date, timedelta

from sqlalchemy import select, text

from app.core.db import get_owner_engine
from app.core.timeutil import today_local
from app.models import Patient, PreauthTask, VerificationRun
from tests.conftest import run_for


def test_recall_list_shows_next_eligible_dates_sorted_and_filterable(nightly, coordinator):
    rows = coordinator.get("/api/recall").json()
    assert rows and rows == sorted(rows, key=lambda r: (r["next_eligible"], r["patient_name"]))
    cleaning = next(r for r in rows if r["patient_name"].startswith("Pruitt-Lindqvist") and r["group"] == "prophy")
    last = today_local() - timedelta(days=95)
    assert cleaning["last_service"] == last.isoformat() and cleaning["limit"] == "1 per 6 months"
    assert date.fromisoformat(cleaning["next_eligible"]) > today_local()
    assert {r["group"] for r in rows} <= {"exam", "prophy", "bitewings", "fmx_pano", "fluoride", "sealant", "perio_maintenance"}
    start, end = today_local(), today_local() + timedelta(days=120)
    window = coordinator.get(f"/api/recall?start={start}&end={end}").json()
    assert window and all(start.isoformat() <= r["next_eligible"] <= end.isoformat() for r in window)
    assert len(window) < len(rows)
    csv = coordinator.get("/api/recall?format=csv")
    assert csv.headers["content-type"].startswith("text/csv") and csv.text.startswith("Patient,Service,Limit")


def test_preauth_tracker_lifecycle(nightly, coordinator):
    db = nightly
    run = run_for(db, "Whitlock")
    tasks = coordinator.get("/api/preauth?status=open").json()["tasks"]
    mine = [t for t in tasks if t["patient_name"].startswith("Whitlock")]
    assert sorted(t["cdt_code"] for t in mine) == ["D2740", "D2950"] and all(t["status"] == "needed" for t in mine)
    detail = coordinator.get(f"/api/runs/{run.id}").json()
    assert len(detail["open_preauth"]) == 2 and detail["status"] == "needs_review"

    owner = coordinator.get("/api/auth/me").json()["id"]
    for t in mine:
        resp = coordinator.patch(f"/api/preauth/{t['id']}", json={"status": "sent", "owner_id": owner, "notes": "submitted on portal"})
        assert resp.status_code == 200 and resp.json()["sent_on"] == today_local().isoformat()
    for t in mine:
        coordinator.patch(f"/api/preauth/{t['id']}", json={"status": "approved", "expires_on": "2027-06-30"})
    db.expire_all()
    detail = coordinator.get(f"/api/runs/{run.id}").json()
    assert detail["open_preauth"] == []
    assert {f["code"] for f in detail["flags"]} >= {"preauth_approved"}
    assert "preauth_required" not in {f["code"] for f in detail["flags"]}
    assert coordinator.patch(f"/api/preauth/{mine[0]['id']}", json={"status": "bogus"}).status_code == 422
    assert all(t.status == "approved" for t in db.scalars(select(PreauthTask).where(PreauthTask.patient_id == run.patient_id)))


def test_preauth_reminders_for_tasks_open_too_long(nightly, coordinator, admin):
    assert not any(t["overdue"] for t in coordinator.get("/api/preauth?status=open").json()["tasks"])
    with get_owner_engine().begin() as conn:
        conn.execute(text("UPDATE preauth_tasks SET created_at = now() - interval '8 days'"))
    tasks = coordinator.get("/api/preauth?status=open").json()
    assert tasks["reminder_days"] == 7 and all(t["overdue"] for t in tasks["tasks"])
    assert all(t["overdue"] for t in coordinator.get("/api/queue").json()["preauth_open"])
    admin.put("/api/settings", json={"values": {"preauth_reminder_days": 30}})                   # configurable
    assert not any(t["overdue"] for t in coordinator.get("/api/preauth?status=open").json()["tasks"])


def test_huddle_sheet(nightly, coordinator):
    day = today_local() + timedelta(days=7)
    sheet = coordinator.get(f"/api/huddle?day={day}").json()
    rows = {r["patient_name"].split(",")[0]: r for r in sheet["rows"]}
    assert len(rows) == 7 and sheet["day"] == day.isoformat()
    assert rows["Brockhurst"]["status_label"] == "Ready to approve" and rows["Brockhurst"]["patient_portion"] == 0.0
    assert rows["Farnsworth-Okoye"]["flags"][0]["severity"] == "block"
    assert rows["Whitlock"]["preauth"] and rows["Whitlock"]["patient_portion"] is not None
    assert rows["Castellanos"]["patient_portion"] is None                       # unknown stays unknown
    assert all(not any(f["severity"] == "info" for f in r["flags"]) for r in sheet["rows"])
    times = [r["time"] for r in sheet["rows"]]
    assert all(t.endswith(("AM", "PM")) for t in times)
    today = coordinator.get("/api/huddle").json()
    assert {r["status_label"] for r in today["rows"]} == {"Not verified"} and len(today["rows"]) == 2
    pdf = coordinator.get(f"/api/huddle?day={day}&format=pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content[:5] == b"%PDF-"


def test_year_end_list_and_csv(nightly, coordinator, front_desk):
    db = nightly
    data = coordinator.get("/api/year-end").json()
    assert data["min_remaining"] == 300.0
    verified = [r for r in data["rows"] if r["verified"]]
    assert [r["remaining"] for r in verified] == sorted((r["remaining"] for r in verified), reverse=True)
    names = {r["patient_name"].split(",")[0] for r in verified}
    assert {"Quintanilla", "Vandersloot", "Solbakken", "Marchetti"} <= names
    assert all(r["remaining"] >= 300 and r["procedures"] and r["benefit_year_ends"] for r in verified)
    # Anthem renews in July, the others on January 1.
    by_name = {r["patient_name"].split(",")[0]: r for r in verified}
    assert by_name["Solbakken"]["benefit_year_ends"].endswith("-06-30")
    assert by_name["Quintanilla"]["benefit_year_ends"].endswith("-12-31")
    # A patient with unscheduled treatment but no verification yet is listed as not verified.
    unverified = [r for r in data["rows"] if not r["verified"]]
    assert "Achebe-Larsson" in {r["patient_name"].split(",")[0] for r in unverified}
    patient = db.scalars(select(Patient).where(Patient.last_name == "Achebe-Larsson")).one()
    assert front_desk.post(f"/api/patients/{patient.id}/verify", json={}).status_code == 200
    after = {r["patient_name"].split(",")[0]: r for r in coordinator.get("/api/year-end").json()["rows"]}
    assert after["Achebe-Larsson"]["verified"] and after["Achebe-Larsson"]["remaining"] == 1240.0
    assert coordinator.get("/api/year-end?min_remaining=1500").json()["rows"][0]["remaining"] >= 1500
    csv = coordinator.get("/api/year-end?format=csv").text.splitlines()
    assert csv[0] == "Patient,Payer,Remaining annual max,Benefit year ends,Unscheduled procedures,Treatment total"
    assert len(csv) > 4


def test_metrics_and_scorecard(nightly, coordinator):
    db = nightly
    queue = coordinator.get("/api/queue").json()
    for item in queue["ready"][:3]:
        coordinator.get(f"/api/runs/{item['run_id']}")
        coordinator.post(f"/api/runs/{item['run_id']}/review-time", json={"seconds": 45})
        coordinator.post(f"/api/runs/{item['run_id']}/review-time", json={"seconds": 45})
        coordinator.post(f"/api/runs/{item['run_id']}/approve", json={})
    db.expire_all()
    run = db.get(VerificationRun, queue["ready"][0]["run_id"])
    assert run.queued_at <= run.sources_received_at <= run.review_opened_at <= run.approved_at
    assert run.review_seconds == 90

    m = coordinator.get("/api/metrics").json()
    assert m["total_runs"] == 24 and m["approved"] == 3
    assert m["verifications_per_week"][0]["count"] == 3
    assert m["median_human_minutes"] == 1.5 and m["median_end_to_end_hours"] is not None
    assert m["exception_rate"] == round(15 / 24, 3)
    top = m["top_missing_fields"]
    assert top and {"payer_name", "label", "count"} <= set(top[0])
    assert any(t["payer_name"] == "Cigna Dental" and t["field"] == "waiting_period.major" for t in top)

    card = {p["payer_name"]: p for p in coordinator.get("/api/scorecard").json()}
    assert len(card) >= 6
    assert card["Delta Dental of Virginia"]["error_rate"] > 0                 # payer error + timeout cases
    assert card["UnitedHealthcare Dental"]["error_rate"] == 0
    assert card["Guardian"]["pct_runs_needing_gap_fill"] == 100.0
    assert card["Guardian"]["pct_fields_from_271"] < card["UnitedHealthcare Dental"]["pct_fields_from_271"]
    assert card["UnitedHealthcare Dental"]["supplied_by"][0]["source"] == "271 (Stedi)"
    assert sum(s["pct"] for s in card["Aetna Dental"]["supplied_by"]) == 100.0


def test_scorecard_tracks_which_source_supplied_each_field(nightly, coordinator):
    from pathlib import Path

    fix = Path(__file__).resolve().parents[1] / "app" / "fixtures" / "extraction"
    run = run_for(nightly, "Whitlock")
    coordinator.post(f"/api/runs/{run.id}/gap-fill/paste", json={"input_type": "portal", "text": (fix / "portal_aetna.txt").read_text()})
    sources = {s["source"] for s in next(p for p in coordinator.get("/api/scorecard").json()
                                         if p["payer_name"] == "Aetna Dental")["supplied_by"]}
    assert {"271 (Stedi)", "Portal paste"} <= sources


def test_patient_page_masks_member_id(nightly, front_desk):
    run = run_for(nightly, "Whitlock")
    page = front_desk.get(f"/api/patients/{run.patient_id}").json()
    assert page["coverages"][0]["member_id_masked"].startswith("•••") and len(page["coverages"][0]["member_id_masked"]) == 7
    assert page["preauth"] and page["treatment_plan"] and page["runs"]
    assert "SYN" not in str(page)
