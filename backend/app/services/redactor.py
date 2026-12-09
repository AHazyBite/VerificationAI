"""Redaction step that runs before any text leaves the server.

Benefit text does not need patient identity. This removes names, DOBs,
member / subscriber IDs, SSNs, addresses, phone numbers and emails, using
both the identifiers we already know for the patient and label patterns
for ones we do not.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date


@dataclass
class KnownIdentity:
    names: list[str] = field(default_factory=list)      # first, last, subscriber names
    dobs: list[str] = field(default_factory=list)       # ISO dates
    ids: list[str] = field(default_factory=list)        # member / subscriber IDs


_NAME_LABELS = (r"patient(?:\s+name)?|member(?:\s+name)?|subscriber(?:\s+name)?|insured(?:\s+name)?|"
                r"policy\s*holder|dependent(?:\s+name)?|employee(?:\s+name)?|name")
_ID_LABELS = (r"member\s*(?:id|#|number|no\.?)|subscriber\s*(?:id|#|number|no\.?)|"
              r"insured\s*id|policy\s*(?:id|#|number|no\.?)|id\s*(?:#|number|no\.?)|"
              r"ssn|social\s*security(?:\s*(?:number|no\.?|#))?|alternate\s*id")
_DOB_LABELS = r"d\.?o\.?b\.?|date\s+of\s+birth|birth\s*date|birthdate|born"
_ADDR_LABELS = r"address|street|city|mailing"
_PHONE_LABELS = r"phone|tel|telephone|mobile|cell|fax"

_LABELLED = [
    (re.compile(rf"(?im)\b((?:{_ID_LABELS})\s*[:#]?\s*)([A-Z0-9][A-Z0-9\-]{{3,}})"), r"\1[REDACTED-ID]"),
    (re.compile(rf"(?im)\b((?:{_DOB_LABELS})\s*[:\-]?\s*)([0-9]{{1,4}}[/\-.][0-9]{{1,2}}[/\-.][0-9]{{1,4}})"),
     r"\1[REDACTED-DOB]"),
    (re.compile(rf"(?im)\b((?:{_DOB_LABELS})\s*[:\-]?\s*)([A-Z][a-z]+\.? \d{{1,2}},? \d{{4}})"), r"\1[REDACTED-DOB]"),
    (re.compile(rf"(?im)^(\s*(?:{_ADDR_LABELS})[^:\n]*:\s*)(.+)$"), r"\1[REDACTED-ADDRESS]"),
    (re.compile(rf"(?im)\b((?:{_PHONE_LABELS})\s*[:#]?\s*)([+()\d][\d\s().\-]{{6,}}\d)"), r"\1[REDACTED-PHONE]"),
    # Name labels: redact up to the next field (two spaces, tab, pipe) or end of line.
    (re.compile(rf"(?im)\b((?:{_NAME_LABELS})\s*:\s*)([A-Za-z][A-Za-z'.\-]*(?:(?:, ?| )[A-Za-z][A-Za-z'.\-]*){{0,4}})"),
     r"\1[REDACTED-NAME]"),
]
_GENERIC = [
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[REDACTED-SSN]"),
    (re.compile(r"(?<!\d)(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}(?!\d)"), "[REDACTED-PHONE]"),
    (re.compile(r"\b[\w.+\-]+@[\w\-]+\.[\w.\-]+\b"), "[REDACTED-EMAIL]"),
    (re.compile(r"(?i)\b\d{1,6}\s+(?:[A-Z0-9][\w.]*\s+){1,4}(?:street|st|avenue|ave|road|rd|drive|dr|lane|ln|"
                r"boulevard|blvd|court|ct|way|circle|cir|pike|place|pl|terrace|ter|highway|hwy)\b\.?"
                r"(?:\s*,?\s*(?:apt|suite|ste|unit|#)\s*[\w\-]+)?"), "[REDACTED-ADDRESS]"),
    (re.compile(r"\b[A-Z][A-Za-z .'\-]{1,30},\s*[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"), "[REDACTED-ADDRESS]"),
]


def _dob_variants(iso: str) -> list[str]:
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return [iso]
    return list({
        iso, d.strftime("%m/%d/%Y"), d.strftime("%m-%d-%Y"), d.strftime("%m/%d/%y"),
        f"{d.month}/{d.day}/{d.year}", f"{d.month}/{d.day}/{d.strftime('%y')}",
        d.strftime("%Y%m%d"), d.strftime("%B %d, %Y"), d.strftime("%b %d, %Y"),
        f"{d.strftime('%B')} {d.day}, {d.year}",
    })


def redact(text: str, known: KnownIdentity | None = None) -> str:
    known = known or KnownIdentity()
    # 1. Exact known values first, longest first, so partial overlaps cannot survive.
    for value in sorted({v for v in known.ids if v and len(v) >= 3}, key=len, reverse=True):
        text = re.sub(re.escape(value), "[REDACTED-ID]", text, flags=re.IGNORECASE)
    for iso in known.dobs:
        for variant in sorted(_dob_variants(iso), key=len, reverse=True):
            text = text.replace(variant, "[REDACTED-DOB]")
    for name in sorted({n for n in known.names if n and len(n) >= 2}, key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", "[REDACTED-NAME]", text, flags=re.IGNORECASE)
    # 2. Label-driven and generic patterns for identifiers we were not told about.
    for pattern, replacement in _LABELLED:
        text = pattern.sub(replacement, text)
    for pattern, replacement in _GENERIC:
        text = pattern.sub(replacement, text)
    return text
