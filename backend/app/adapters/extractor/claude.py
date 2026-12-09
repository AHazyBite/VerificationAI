"""ClaudeExtractor: Phase 3 stub. Not enabled; EXTRACTOR=mock is the default.

Plan for Phase 3 (needs approval first: it is a paid service that receives
benefit text):
- Anthropic Messages API from a HIPAA-ready organization with a signed BAA.
- Structured JSON output: one object per target field with value,
  confidence, and the exact source snippet.
- No Batch API and no Files API.
- `external = True`: the extraction service runs the redactor on the text
  before calling extract(), so names, DOBs, member/subscriber IDs, addresses
  and phone numbers never leave the server.
- Model ID comes from settings (default to the current most capable model).
"""
from __future__ import annotations

from app.adapters.extractor.base import ExtractedField


class ClaudeExtractor:
    external = True

    def extract(self, text: str, target_fields: list[str]) -> list[ExtractedField]:
        raise NotImplementedError("ClaudeExtractor is a Phase 3 stub")
