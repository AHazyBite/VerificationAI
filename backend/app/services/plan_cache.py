"""Plan cache: benefits shared by everyone on payer ID + group number.

An entry is valid while (a) it has not passed its TTL (default 90 days) and
(b) it belongs to the plan's current benefit year. At the start of a new
benefit year the old entry stops matching, which is the auto-invalidation.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.breakdown import SRC_CACHE, BenefitBreakdown, FieldValue, is_plan_level
from app.core.timeutil import today_local
from app.models import PlanCacheEntry
from app.rules.engine import benefit_year_start


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_valid_entry(db: Session, practice_id: int, payer_id: str, group_number: str,
                    start_month: int, today: date | None = None,
                    now: datetime | None = None) -> PlanCacheEntry | None:
    today = today or today_local()
    now = now or _now()
    year_start = benefit_year_start(today, start_month)
    return db.scalars(
        select(PlanCacheEntry).where(
            PlanCacheEntry.practice_id == practice_id,
            PlanCacheEntry.payer_id == payer_id,
            PlanCacheEntry.group_number == group_number,
            PlanCacheEntry.invalidated_at.is_(None),
            PlanCacheEntry.expires_at > now,
            PlanCacheEntry.benefit_year_start == year_start,
        ).order_by(PlanCacheEntry.id.desc())
    ).first()


def cached_fields(entry: PlanCacheEntry | None) -> BenefitBreakdown:
    """Cached values, relabelled source=plan_cache with the original source kept in origin."""
    bd = BenefitBreakdown()
    if entry is None:
        return bd
    for path, raw in (entry.fields or {}).items():
        fv = FieldValue(**raw)
        bd.fields[path] = FieldValue(value=fv.value, source=SRC_CACHE, origin=fv.origin or fv.source,
                                     confidence=fv.confidence, as_of=fv.as_of, snippet_id=fv.snippet_id)
    return bd


def store_fields(db: Session, practice_id: int, payer_id: str, group_number: str, start_month: int,
                 fields: dict[str, FieldValue], ttl_days: int, today: date | None = None,
                 now: datetime | None = None) -> PlanCacheEntry | None:
    """Merge plan-level fields into the current entry (creating one if needed)."""
    plan_fields = {p: fv for p, fv in fields.items() if is_plan_level(p) and fv.source != SRC_CACHE}
    if not plan_fields:
        return None
    today = today or today_local()
    now = now or _now()
    entry = get_valid_entry(db, practice_id, payer_id, group_number, start_month, today, now)
    if entry is None:
        entry = PlanCacheEntry(
            practice_id=practice_id, payer_id=payer_id, group_number=group_number, fields={},
            cached_at=now, expires_at=now + timedelta(days=ttl_days),
            benefit_year_start=benefit_year_start(today, start_month),
        )
        db.add(entry)
    merged = dict(entry.fields or {})
    for path, fv in plan_fields.items():
        merged[path] = fv.model_dump(exclude={"snippet"})
    entry.fields = merged
    db.flush()
    return entry


def invalidate(db: Session, practice_id: int, payer_id: str, group_number: str) -> int:
    rows = db.scalars(select(PlanCacheEntry).where(
        PlanCacheEntry.practice_id == practice_id, PlanCacheEntry.payer_id == payer_id,
        PlanCacheEntry.group_number == group_number, PlanCacheEntry.invalidated_at.is_(None))).all()
    for row in rows:
        row.invalidated_at = _now()
    return len(rows)
