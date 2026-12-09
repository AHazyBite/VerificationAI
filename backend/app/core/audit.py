"""Append-only, hash-chained audit log.

- The application's database role has INSERT and SELECT only on audit_log.
- A trigger rejects UPDATE, DELETE and TRUNCATE for every role.
- Each row stores the previous row's hash, so removing or editing a row
  breaks the chain (see verify_chain).
Details hold record IDs and field paths, never names or member IDs.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditLog

GENESIS = "0" * 64
_LOCK_KEY = 7_270_271

ACTIONS = {"login", "logout", "failed_login", "mfa_enrolled", "view", "edit", "approve", "export",
           "print", "settings_change", "upload", "run_requested", "preauth_update", "user_change"}


def _hash(prev: str, ts: datetime, practice_id, user_id, action, entity_type, entity_id, detail: dict) -> str:
    payload = json.dumps(
        [prev, ts.astimezone(timezone.utc).isoformat(timespec="microseconds"), practice_id, user_id,
         action, entity_type, entity_id, detail],
        sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def record(db: Session, action: str, *, user_id: int | None = None, practice_id: int | None = None,
           entity_type: str | None = None, entity_id: int | None = None, detail: dict | None = None) -> AuditLog:
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action: {action}")
    detail = detail or {}
    # Serialize writers so the chain has exactly one tail.
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
    prev = db.scalar(select(AuditLog.row_hash).order_by(AuditLog.id.desc()).limit(1)) or GENESIS
    ts = datetime.now(timezone.utc)
    row = AuditLog(ts=ts, practice_id=practice_id, user_id=user_id, action=action,
                   entity_type=entity_type, entity_id=entity_id, detail=detail, prev_hash=prev,
                   row_hash=_hash(prev, ts, practice_id, user_id, action, entity_type, entity_id, detail))
    db.add(row)
    db.flush()
    return row


def verify_chain(db: Session) -> tuple[bool, int | None]:
    """Returns (ok, id of the first bad row)."""
    return check_rows(db.scalars(select(AuditLog).order_by(AuditLog.id)).yield_per(500))


def check_rows(rows) -> tuple[bool, int | None]:
    prev = GENESIS
    for row in rows:
        expected = _hash(prev, row.ts, row.practice_id, row.user_id, row.action,
                         row.entity_type, row.entity_id, row.detail)
        if row.prev_hash != prev or row.row_hash != expected:
            return False, row.id
        prev = row.row_hash
    return True, None
