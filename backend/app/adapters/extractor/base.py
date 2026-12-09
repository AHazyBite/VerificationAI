"""Extractor interface (gap fill).

Input is content a staff member pasted or uploaded: payer portal text, a
benefits PDF, or a Vyne Trellis ClearCoverage breakdown. Nothing here logs in
to or fetches from any website.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

INPUT_TYPES = ("trellis", "portal", "pdf")


@dataclass
class ExtractedField:
    path: str
    value: object
    confidence: float
    snippet: str      # the source text this value came from


class Extractor(Protocol):
    # True when the text is sent to an outside service; the caller must redact first.
    external: bool

    def extract(self, text: str, target_fields: list[str]) -> list[ExtractedField]: ...


def pdf_to_text(data: bytes) -> str:
    """Text layer of an uploaded PDF (no OCR)."""
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)
