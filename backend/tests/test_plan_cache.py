from datetime import date, datetime, timedelta, timezone

from app.breakdown import SRC_CACHE, FieldValue
from app.models import Practice
from app.services import plan_cache as pc


def setup(db) -> int:
    practice = Practice(name="Test", settings={})
    db.add(practice)
    db.flush()
    return practice.id


def fields():
    return {
        "coinsurance.basic": FieldValue(value=80, source="edi_271:stedi"),
        "waiting_period.major": FieldValue(value=12, source="document_extraction:trellis", confidence=0.95),
        "annual_max.remaining": FieldValue(value=900, source="edi_271:stedi"),       # patient-specific
        "eligibility.status": FieldValue(value="active", source="edi_271:stedi"),    # patient-specific
    }


def test_only_plan_level_fields_are_cached(db):
    pid = setup(db)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=date(2026, 3, 1))
    entry = pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 3, 2))
    assert sorted(entry.fields) == ["coinsurance.basic", "waiting_period.major"]


def test_cached_values_are_labelled_plan_cache_and_keep_their_origin(db):
    pid = setup(db)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=date(2026, 3, 1))
    bd = pc.cached_fields(pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 3, 2)))
    fv = bd.fields["waiting_period.major"]
    assert (fv.value, fv.source, fv.origin, fv.confidence) == (12, SRC_CACHE, "document_extraction:trellis", 0.95)


def test_keyed_by_payer_and_group(db):
    pid = setup(db)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=date(2026, 3, 1))
    assert pc.get_valid_entry(db, pid, "54084", "10022", 1, today=date(2026, 3, 2)) is None
    assert pc.get_valid_entry(db, pid, "62308", "10010", 1, today=date(2026, 3, 2)) is None


def test_ttl_expiry(db):
    pid = setup(db)
    t0 = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=t0.date(), now=t0)
    assert pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 5, 29), now=t0 + timedelta(days=89)) is not None
    assert pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 5, 31), now=t0 + timedelta(days=91)) is None


def test_configurable_ttl(db):
    pid = setup(db)
    t0 = datetime(2026, 3, 1, 12, tzinfo=timezone.utc)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=10, today=t0.date(), now=t0)
    assert pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 3, 12), now=t0 + timedelta(days=11)) is None


def test_invalidated_at_start_of_benefit_year(db):
    """Cached December 20 with a 90-day TTL: still inside the TTL on January 2,
    but the calendar-year plan has rolled over, so the entry no longer applies."""
    pid = setup(db)
    t0 = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=t0.date(), now=t0)
    assert pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 12, 31), now=t0 + timedelta(days=11)) is not None
    assert pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2027, 1, 2), now=t0 + timedelta(days=13)) is None


def test_plan_year_rollover_uses_the_plans_start_month(db):
    pid = setup(db)
    t0 = datetime(2026, 6, 20, 12, tzinfo=timezone.utc)
    pc.store_fields(db, pid, "84103", "AN-2210", 7, fields(), ttl_days=90, today=t0.date(), now=t0)
    assert pc.get_valid_entry(db, pid, "84103", "AN-2210", 7, today=date(2026, 6, 30), now=t0 + timedelta(days=10)) is not None
    assert pc.get_valid_entry(db, pid, "84103", "AN-2210", 7, today=date(2026, 7, 1), now=t0 + timedelta(days=11)) is None
    # A July-renewing plan is NOT invalidated on January 1.
    t1 = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    pc.store_fields(db, pid, "84103", "AN-2210", 7, fields(), ttl_days=90, today=t1.date(), now=t1)
    assert pc.get_valid_entry(db, pid, "84103", "AN-2210", 7, today=date(2027, 1, 2), now=t1 + timedelta(days=13)) is not None


def test_new_fields_merge_into_the_current_entry(db):
    pid = setup(db)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=date(2026, 3, 1))
    pc.store_fields(db, pid, "54084", "10010", 1, {"missing_tooth_clause": FieldValue(value=True, source="manual")},
                    ttl_days=90, today=date(2026, 3, 5))
    entry = pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 3, 6))
    assert sorted(entry.fields) == ["coinsurance.basic", "missing_tooth_clause", "waiting_period.major"]


def test_values_read_from_the_cache_are_not_written_back(db):
    pid = setup(db)
    cached = {"coinsurance.basic": FieldValue(value=80, source=SRC_CACHE, origin="edi_271:stedi")}
    assert pc.store_fields(db, pid, "54084", "10010", 1, cached, ttl_days=90, today=date(2026, 3, 1)) is None


def test_manual_invalidate(db):
    pid = setup(db)
    pc.store_fields(db, pid, "54084", "10010", 1, fields(), ttl_days=90, today=date(2026, 3, 1))
    assert pc.invalidate(db, pid, "54084", "10010") == 1
    assert pc.get_valid_entry(db, pid, "54084", "10010", 1, today=date(2026, 3, 2)) is None
