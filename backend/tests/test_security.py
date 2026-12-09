"""Security controls: roles on every endpoint, MFA, lockout, sessions, CSRF,
field encryption, audit immutability, headers, uploads, production guard."""
import re
from datetime import datetime, timedelta, timezone

import pyotp
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.api.deps import ADMIN, EDIT, PUBLIC_PATHS, VIEW
from app.cli import DEV_PASSWORD, DEV_TOTP_SECRET
from app.core import audit
from app.core.db import get_owner_engine
from app.main import app
from app.models import AuditLog, PatientCoverage, User, UserSession
from tests.conftest import run_for


def api_routes():
    out = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith("/api"):
            for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
                out.append((method, path, route))
    return out


def required_roles(route) -> tuple | None:
    found = None
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        roles = getattr(dep.call, "required_roles", None)
        if roles is not None:
            found = roles
        stack.extend(dep.dependencies)
    return found


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


# --------------------------------------------------------------------------- roles
def test_every_endpoint_declares_a_role_check():
    routes = api_routes()
    assert len(routes) > 30
    for method, path, route in routes:
        if path in PUBLIC_PATHS:
            continue
        assert required_roles(route), f"{method} {path} has no role check"


def test_only_health_and_login_are_public():
    assert PUBLIC_PATHS == {"/api/health", "/api/auth/login"}


@pytest.mark.parametrize("method,path", [(m, p) for m, p, _ in api_routes() if p not in PUBLIC_PATHS])
def test_unauthenticated_requests_are_rejected(make_client, seeded, method, path):
    resp = make_client().client.request(method, concrete(path), json={})
    assert resp.status_code == 401, f"{method} {path} -> {resp.status_code}"


def test_front_desk_cannot_edit_approve_or_administer(front_desk):
    checked = 0
    for method, path, route in api_routes():
        roles = required_roles(route)
        if path in PUBLIC_PATHS or roles is None or "front_desk" in roles:
            continue
        resp = front_desk.client.request(method, concrete(path), json={}, headers=front_desk._headers())
        assert resp.status_code == 403, f"front_desk {method} {path} -> {resp.status_code}"
        checked += 1
    assert checked >= 14


def test_coordinator_cannot_administer(coordinator):
    for method, path, route in api_routes():
        if required_roles(route) == ADMIN:
            resp = coordinator.client.request(method, concrete(path), json={}, headers=coordinator._headers())
            assert resp.status_code == 403, f"coordinator {method} {path}"


def test_role_matrix_is_what_the_brief_says():
    matrix = {(m, p): required_roles(r) for m, p, r in api_routes()}
    for key in [("POST", "/api/runs/{run_id}/approve"), ("POST", "/api/runs/bulk-approve"),
                ("POST", "/api/runs/{run_id}/fields"), ("POST", "/api/runs/{run_id}/gap-fill/paste"),
                ("POST", "/api/runs/{run_id}/gap-fill/upload"), ("POST", "/api/gap-tasks/{task_id}/dismiss"),
                ("PATCH", "/api/preauth/{task_id}")]:
        assert matrix[key] == EDIT, key
    for key in [("GET", "/api/runs/{run_id}"), ("GET", "/api/runs/{run_id}/pdf"), ("GET", "/api/huddle"),
                ("GET", "/api/queue"), ("GET", "/api/recall"), ("GET", "/api/year-end")]:
        assert matrix[key] == VIEW, key
    for key in [("GET", "/api/settings"), ("PUT", "/api/settings"), ("GET", "/api/users"), ("POST", "/api/users"),
                ("PATCH", "/api/users/{user_id}"), ("GET", "/api/audit"), ("PATCH", "/api/payers/{payer_row_id}")]:
        assert matrix[key] == ADMIN, key


def test_front_desk_can_view_breakdown_estimate_and_huddle(nightly, front_desk):
    run = run_for(nightly, "Brockhurst")
    detail = front_desk.get(f"/api/runs/{run.id}")
    assert detail.status_code == 200 and detail.json()["estimate"]["disclaimer"] == "Estimate, not a guarantee of payment."
    assert front_desk.get("/api/huddle").status_code == 200
    assert front_desk.get(f"/api/runs/{run.id}/pdf").content[:5] == b"%PDF-"


# --------------------------------------------------------------------------- MFA, lockout, sessions, CSRF
def test_password_alone_is_not_enough(seeded, make_client):
    c = make_client()
    assert c.client.post("/api/auth/login", json={"email": "admin@leesburg.test", "password": DEV_PASSWORD}).json() == {"mfa": "verify"}
    assert c.get("/api/queue").status_code == 401
    assert c.get("/api/queue").json()["detail"] == "mfa_required"
    assert c.post("/api/auth/mfa", json={"code": "000000"}).status_code == 401
    assert c.post("/api/auth/mfa", json={"code": pyotp.TOTP(DEV_TOTP_SECRET).now()}).status_code == 200
    assert c.get("/api/queue").status_code == 200


def test_new_user_must_enroll_totp(admin, make_client, seeded):
    resp = admin.post("/api/users", json={"email": "new@leesburg.test", "name": "New Person", "role": "front_desk",
                                          "password": "a-long-synthetic-pass"})
    assert resp.status_code == 200, resp.text
    c = make_client()
    login = c.client.post("/api/auth/login", json={"email": "new@leesburg.test", "password": "a-long-synthetic-pass"}).json()
    assert login["mfa"] == "enroll" and login["otpauth_uri"].startswith("otpauth://totp/")
    assert c.get("/api/huddle").status_code == 401
    assert c.post("/api/auth/mfa", json={"code": pyotp.TOTP(login["secret"]).now()}).status_code == 200
    assert c.get("/api/huddle").status_code == 200
    assert seeded.scalars(select(User).where(User.email == "new@leesburg.test")).one().totp_confirmed


def test_weak_password_rejected(admin):
    resp = admin.post("/api/users", json={"email": "x@leesburg.test", "name": "X", "role": "front_desk", "password": "short"})
    assert resp.status_code == 422


def test_passwords_are_argon2id(seeded):
    assert seeded.scalars(select(User)).first().password_hash.startswith("$argon2id$")


def test_lockout_after_repeated_failures(seeded, make_client):
    c = make_client()
    for _ in range(5):
        assert c.client.post("/api/auth/login", json={"email": "coordinator@leesburg.test", "password": "wrong-password"}).status_code == 401
    locked = c.client.post("/api/auth/login", json={"email": "coordinator@leesburg.test", "password": DEV_PASSWORD})
    assert locked.status_code == 423
    actions = [r.detail.get("reason") for r in seeded.scalars(
        select(AuditLog).where(AuditLog.action == "failed_login").order_by(AuditLog.id.desc()).limit(6))]
    assert actions[0] == "locked" and actions.count("bad_credentials") == 5


def test_unknown_email_looks_like_a_wrong_password(seeded, make_client):
    resp = make_client().client.post("/api/auth/login", json={"email": "nobody@leesburg.test", "password": "whatever-123"})
    assert resp.status_code == 401 and resp.json() == {"detail": "invalid_credentials"}


def test_session_cookie_flags(seeded, make_client):
    c = make_client()
    resp = c.client.post("/api/auth/login", json={"email": "admin@leesburg.test", "password": DEV_PASSWORD})
    cookies = resp.headers.get_list("set-cookie")
    sid = next(h for h in cookies if h.startswith("sid="))
    assert "HttpOnly" in sid and "Secure" in sid and "SameSite=strict" in sid
    csrf = next(h for h in cookies if h.startswith("csrf="))
    assert "Secure" in csrf and "SameSite=strict" in csrf and "HttpOnly" not in csrf


def test_idle_timeout_15_minutes(seeded, coordinator):
    assert coordinator.get("/api/queue").status_code == 200
    with get_owner_engine().begin() as conn:
        conn.execute(text("UPDATE sessions SET last_seen_at = :t"), {"t": datetime.now(timezone.utc) - timedelta(minutes=16)})
    assert coordinator.get("/api/queue").status_code == 401
    assert seeded.scalars(select(UserSession)).all() == []


def test_session_slides_while_active(seeded, coordinator):
    with get_owner_engine().begin() as conn:
        conn.execute(text("UPDATE sessions SET last_seen_at = :t"), {"t": datetime.now(timezone.utc) - timedelta(minutes=14)})
    assert coordinator.get("/api/queue").status_code == 200
    seeded.expire_all()
    assert seeded.scalars(select(UserSession)).one().last_seen_at > datetime.now(timezone.utc) - timedelta(minutes=1)


def test_csrf_token_required_for_changes(nightly, coordinator):
    run = run_for(nightly, "Brockhurst")
    assert coordinator.client.post(f"/api/runs/{run.id}/approve", json={}).status_code == 403
    assert coordinator.client.post(f"/api/runs/{run.id}/approve", json={}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert coordinator.post(f"/api/runs/{run.id}/approve", json={}).status_code == 200


def test_logout_ends_the_session(coordinator):
    assert coordinator.post("/api/auth/logout").status_code == 200
    assert coordinator.get("/api/queue").status_code == 401


def test_deactivating_a_user_ends_their_sessions(admin, coordinator, seeded):
    target = seeded.scalars(select(User).where(User.email == "coordinator@leesburg.test")).one()
    assert admin.patch(f"/api/users/{target.id}", json={"is_active": False}).status_code == 200
    assert coordinator.get("/api/queue").status_code == 401


# --------------------------------------------------------------------------- encryption at rest
def test_member_ids_subscriber_ids_and_dob_are_encrypted_in_the_database(seeded):
    from app import seed_data as sd

    with get_owner_engine().connect() as conn:
        rows = conn.execute(text("SELECT member_id, subscriber_id, subscriber_dob FROM patient_coverages")).all()
        dobs = conn.execute(text("SELECT dob FROM patients")).scalars().all()
        dump = conn.execute(text("SELECT string_agg(t::text, ' ') FROM (SELECT * FROM patient_coverages) t")).scalar()
        dump += conn.execute(text("SELECT string_agg(t::text, ' ') FROM (SELECT * FROM patients) t")).scalar()
    assert rows and all(v.startswith("v1:") for row in rows for v in row)
    assert all(v.startswith("v1:") for v in dobs)
    for p in sd.PATIENTS:
        assert p.member_id not in dump and p.dob not in dump
    # and they decrypt through the ORM
    cov = seeded.scalars(select(PatientCoverage)).first()
    assert cov.member_id.startswith("SYN")


def test_encryption_is_authenticated_and_randomized():
    from cryptography.exceptions import InvalidTag

    from app.core.crypto import decrypt_field, encrypt_field

    a, b = encrypt_field("SYN123"), encrypt_field("SYN123")
    assert a != b and decrypt_field(a) == decrypt_field(b) == "SYN123"
    tampered = a[:-4] + ("AAAA" if not a.endswith("AAAA") else "BBBB")
    with pytest.raises(InvalidTag):
        decrypt_field(tampered)


def test_no_ssn_column_exists():
    with get_owner_engine().connect() as conn:
        cols = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_schema='public'")).scalars().all()
    assert not [c for c in cols if "ssn" in c or "social" in c]


# --------------------------------------------------------------------------- audit log
def test_app_role_cannot_update_or_delete_audit_rows(seeded, coordinator):
    db = seeded
    assert db.scalars(select(AuditLog)).first() is not None
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(DBAPIError) as err:
            db.execute(text(statement))
        db.rollback()
        assert "permission denied" in str(err.value.orig)


def test_trigger_blocks_even_the_owner():
    for statement in ("UPDATE audit_log SET action = 'x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(DBAPIError) as err:
            with get_owner_engine().begin() as conn:
                conn.execute(text(statement))
        assert "append-only" in str(err.value.orig)


def test_each_row_stores_the_previous_rows_hash(seeded, coordinator):
    rows = seeded.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert len(rows) >= 2
    for prev, row in zip(rows, rows[1:]):
        assert row.prev_hash == prev.row_hash
    assert audit.verify_chain(seeded) == (True, None)


def test_chain_detects_edits_and_removed_rows(seeded, coordinator, admin):
    import copy

    rows = seeded.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert audit.check_rows(rows) == (True, None)
    edited = [copy.copy(r) for r in rows]
    edited[1].action = "view"
    edited[1].detail = {"changed": True}
    assert audit.check_rows(edited) == (False, rows[1].id)
    removed = rows[:1] + rows[2:]
    assert audit.check_rows(removed) == (False, rows[2].id)


def test_actions_are_audited(nightly, coordinator, admin):
    db = nightly
    run = run_for(db, "Brockhurst")
    start = db.scalar(select(AuditLog.id).order_by(AuditLog.id.desc()).limit(1))
    coordinator.get(f"/api/runs/{run.id}")
    coordinator.get(f"/api/runs/{run.id}/pdf")
    coordinator.get("/api/year-end?format=csv")
    coordinator.get("/api/huddle?format=pdf")
    coordinator.post(f"/api/runs/{run.id}/approve", json={})
    admin.put("/api/settings", json={"values": {"plan_cache_ttl_days": 60}})
    coordinator.post("/api/auth/logout")
    actions = [r.action for r in db.scalars(select(AuditLog).where(AuditLog.id > start).order_by(AuditLog.id))]
    assert actions == ["view", "print", "export", "print", "approve", "settings_change", "logout"]
    logins = db.scalars(select(AuditLog).where(AuditLog.action == "login")).all()
    assert logins


def test_audit_details_hold_ids_not_identity(nightly, coordinator):
    from app import seed_data as sd

    run = run_for(nightly, "Brockhurst")
    coordinator.get(f"/api/runs/{run.id}")
    coordinator.post(f"/api/runs/{run.id}/approve", json={})
    blob = " ".join(str(r.detail) for r in nightly.scalars(select(AuditLog)))
    for p in sd.PATIENTS:
        assert p.last not in blob and p.member_id not in blob


# --------------------------------------------------------------------------- headers, uploads, health, errors
def test_security_headers(coordinator):
    headers = coordinator.get("/api/queue").headers
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["strict-transport-security"].startswith("max-age=31536000")
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"


def test_health_returns_no_data(make_client):
    resp = make_client().client.get("/api/health")
    assert resp.status_code == 204 and resp.content == b""


def test_upload_type_and_size_are_validated(nightly, coordinator, monkeypatch):
    from app.core.config import get_settings

    run = run_for(nightly, "Zielinski")
    url = f"/api/runs/{run.id}/gap-fill/upload"
    exe = coordinator.post(url, data={"input_type": "pdf"}, files={"file": ("benefits.pdf", b"MZ\x90\x00\x03binary", "application/pdf")})
    assert exe.status_code == 415                                   # judged by content, not name
    text_as_pdf = coordinator.post(url, data={"input_type": "pdf"}, files={"file": ("a.pdf", b"just text", "application/pdf")})
    assert text_as_pdf.status_code == 415
    broken = coordinator.post(url, data={"input_type": "pdf"}, files={"file": ("a.pdf", b"%PDF-1.7 not really", "application/pdf")})
    assert broken.status_code == 422
    assert coordinator.post(url, data={"input_type": "exe"}, files={"file": ("a.txt", b"x", "text/plain")}).status_code == 422
    assert coordinator.post(url, data={"input_type": "portal"}, files={"file": ("a.txt", b"", "text/plain")}).status_code == 422
    monkeypatch.setattr(get_settings(), "max_upload_bytes", 100)
    big = coordinator.post(url, data={"input_type": "portal"}, files={"file": ("a.txt", b"x" * 500, "text/plain")})
    assert big.status_code == 413


def test_uploads_are_stored_outside_the_web_root_with_generated_names(nightly, coordinator):
    from pathlib import Path

    from app.core.config import get_settings
    from app.models import UploadedDocument

    run = run_for(nightly, "Zielinski")
    coordinator.post(f"/api/runs/{run.id}/gap-fill/upload", data={"input_type": "portal"},
                     files={"file": ("../../evil name.txt", b"Waiting Periods\nBasic: None\n", "text/plain")})
    doc = nightly.scalars(select(UploadedDocument).order_by(UploadedDocument.id.desc())).first()
    path = Path(doc.storage_path)
    assert path.parent == Path(get_settings().data_dir) / "uploads" and path.name == f"doc-{doc.id}.bin"
    assert oct(path.stat().st_mode)[-3:] == "600"


def test_validation_errors_do_not_echo_input(coordinator, nightly):
    run = run_for(nightly, "Zielinski")
    resp = coordinator.post(f"/api/runs/{run.id}/gap-fill/paste", json={"input_type": 5, "text": {"secret": "SYN999"}})
    assert resp.status_code == 422 and "SYN999" not in resp.text


def test_other_practice_records_are_not_found(coordinator):
    assert coordinator.get("/api/runs/999999").status_code == 404
    assert coordinator.get("/api/patients/999999").status_code == 404


def test_production_refuses_default_secrets(tmp_path):
    from app.core.config import Settings

    with pytest.raises(RuntimeError) as err:
        Settings(app_env="production").assert_safe_to_start()
    message = str(err.value)
    assert "DATABASE_URL" in message and "SESSION_SECRET" in message and "FIELD_KEY_FILE" in message
    zero_key = tmp_path / "zero.key"
    zero_key.write_text("00" * 32)
    with pytest.raises(RuntimeError):
        Settings(app_env="production", database_url="postgresql+psycopg://a:real@db/x",
                 owner_database_url="postgresql+psycopg://o:real@db/x", session_secret="x" * 40,
                 field_key_file=str(zero_key)).assert_safe_to_start()
    good_key = tmp_path / "field.key"
    good_key.write_text("ab" * 32)
    Settings(app_env="production", database_url="postgresql+psycopg://a:real@db/x",
             owner_database_url="postgresql+psycopg://o:real@db/x", session_secret="x" * 40,
             field_key_file=str(good_key)).assert_safe_to_start()
    Settings(app_env="development").assert_safe_to_start()


def test_api_docs_are_not_exposed(make_client):
    c = make_client().client
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404
