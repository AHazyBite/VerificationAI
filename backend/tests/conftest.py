"""Tests run against a real Postgres (JSONB, SKIP LOCKED, role privileges).

Defaults target the local dev database server; override with TEST_DATABASE_URL
and TEST_OWNER_DATABASE_URL. Only synthetic data is ever used.
"""
from __future__ import annotations

import os
import tempfile
from datetime import timedelta

_DEFAULT_APP = "postgresql+psycopg://verify_app:dev_app_password@127.0.0.1:5433/verify_test"
_DEFAULT_OWNER = "postgresql+psycopg://verify_owner:dev_owner_password@127.0.0.1:5433/verify_test"
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", _DEFAULT_APP)
os.environ["OWNER_DATABASE_URL"] = os.environ.get("TEST_OWNER_DATABASE_URL", _DEFAULT_OWNER)
os.environ["APP_ENV"] = "test"
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="verify-test-")
os.environ["OD_WRITE_ENABLED"] = "true"
os.environ["PMS_ADAPTER"] = "mock"
os.environ["ELIGIBILITY_ADAPTER"] = "mock"
os.environ["TIMEZONE"] = "America/New_York"

import pyotp  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.cli import DEV_PASSWORD, DEV_TOTP_SECRET  # noqa: E402
from app.core.db import SessionLocal, get_owner_engine  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    """Fresh schema from the real migrations, as the owner role."""
    from app.cli import cmd_migrate

    engine = get_owner_engine()
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cmd_migrate(None)
    yield


def _reset() -> None:
    # audit_log is append-only even for the owner, so it is never cleared.
    with get_owner_engine().begin() as conn:
        tables = [r[0] for r in conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename NOT IN ('audit_log', 'alembic_version')"))]
        conn.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))


@pytest.fixture
def db(schema):
    _reset()
    session = SessionLocal()
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def seeded(db):
    """Synthetic practice, three users, 30 patients, schedule."""
    from app.cli import cmd_seed

    assert cmd_seed(None) == 0
    return db


@pytest.fixture
def practice_id(seeded) -> int:
    from app.models import Practice

    return seeded.query(Practice).first().id


@pytest.fixture
def nightly(seeded):
    """Seed + the nightly primary job, run inline."""
    from app.cli import cmd_run_nightly

    assert cmd_run_nightly(None) == 0
    seeded.expire_all()
    return seeded


class ApiClient:
    def __init__(self, client):
        self.client = client

    def _headers(self) -> dict:
        token = self.client.cookies.get("csrf")
        return {"X-CSRF-Token": token} if token else {}

    def login(self, email: str, password: str = DEV_PASSWORD, secret: str = DEV_TOTP_SECRET):
        resp = self.client.post("/api/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200, resp.text
        resp = self.client.post("/api/auth/mfa", json={"code": pyotp.TOTP(secret).now()}, headers=self._headers())
        assert resp.status_code == 200, resp.text
        return self

    def get(self, url, **kw):
        return self.client.get(url, **kw)

    def post(self, url, **kw):
        return self.client.post(url, headers={**self._headers(), **kw.pop("headers", {})}, **kw)

    def patch(self, url, **kw):
        return self.client.patch(url, headers={**self._headers(), **kw.pop("headers", {})}, **kw)

    def put(self, url, **kw):
        return self.client.put(url, headers={**self._headers(), **kw.pop("headers", {})}, **kw)


@pytest.fixture
def make_client():
    from fastapi.testclient import TestClient

    from app.main import app

    def _make() -> ApiClient:
        # https so Secure cookies are sent, as they are behind the proxy.
        return ApiClient(TestClient(app, base_url="https://testserver"))

    return _make


@pytest.fixture
def coordinator(seeded, make_client) -> ApiClient:
    return make_client().login("coordinator@leesburg.test")


@pytest.fixture
def admin(seeded, make_client) -> ApiClient:
    return make_client().login("admin@leesburg.test")


@pytest.fixture
def front_desk(seeded, make_client) -> ApiClient:
    return make_client().login("frontdesk@leesburg.test")


def run_for(db: Session, last_name: str):
    """Latest run for a seeded patient, by last name."""
    from sqlalchemy import select

    from app.models import Patient, VerificationRun

    return db.scalars(select(VerificationRun).join(Patient, Patient.id == VerificationRun.patient_id)
                      .where(Patient.last_name == last_name).order_by(VerificationRun.id.desc())).first()
