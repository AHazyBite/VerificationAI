"""Builds adapters from settings. Everything defaults to mocks, so the stack
runs with no credentials."""
from __future__ import annotations

from app.core.config import Settings, get_settings
from app.core.db import SessionLocal


def get_pms(settings: Settings | None = None):
    s = settings or get_settings()
    if s.pms_adapter == "csv":
        from app.adapters.pms.csv_import import CsvImportPMS
        return CsvImportPMS(s.csv_import_dir)
    if s.pms_adapter == "opendental":
        from app.adapters.pms.opendental import OpenDentalApiPMS
        keys = s.resolved_od_keys()
        if keys is None:
            raise RuntimeError("PMS_ADAPTER=opendental needs OPENDENTAL_KEYS_FILE")
        return OpenDentalApiPMS(s.opendental_base_url, keys[0], keys[1], write_enabled=s.od_write_enabled)
    from app.adapters.pms.mock import MockPMS
    return MockPMS(session_factory=SessionLocal)


def get_eligibility_sources(settings: Settings | None = None) -> list:
    """Ordered: primary first, then fallback."""
    s = settings or get_settings()
    sources: list = []
    if s.eligibility_adapter == "stedi":
        from app.adapters.eligibility.stedi import StediEligibility
        key = s.resolved_stedi_key()
        if not key:
            raise RuntimeError("ELIGIBILITY_ADAPTER=stedi needs STEDI_API_KEY_FILE")
        sources.append(StediEligibility(key, s.stedi_base_url, s.provider_npi, s.provider_name,
                                        timeout_seconds=s.stedi_timeout_seconds))
    else:
        from app.adapters.eligibility.mock import MockEligibility
        sources.append(MockEligibility())
    if s.eligibility_fallback == "opendental_stored":
        from app.adapters.eligibility.opendental_stored import OpenDentalStoredEligibility
        keys = s.resolved_od_keys()
        if keys:
            sources.append(OpenDentalStoredEligibility(s.opendental_base_url, keys[0], keys[1]))
    return sources


def get_extractor(settings: Settings | None = None):
    s = settings or get_settings()
    if s.extractor == "claude":
        from app.adapters.extractor.claude import ClaudeExtractor
        return ClaudeExtractor()
    from app.adapters.extractor.mock import MockExtractor
    return MockExtractor()
