"""MockExtractor: deterministic, runs entirely on this server.

Reads "label / value" lines (colon, tab, dot leaders or wide spacing) under
optional section headings and maps them to canonical fields. A value is
returned only when the line states it; nothing is guessed.
"""
from __future__ import annotations

import re
from datetime import datetime

from app.adapters.extractor.base import ExtractedField
from app.cdt import FREQUENCY_GROUPS

CATEGORY_WORDS = [
    ("diagnostic", r"diagnostic"),
    ("preventive", r"preventive|preventative"),
    ("basic", r"basic|restorative|fillings"),
    ("endo", r"endo"),
    ("perio", r"perio"),
    ("oral_surgery", r"oral surgery|surgery|extractions"),
    ("prosthodontics", r"prosth|dentures|bridges"),
    ("major", r"major|crowns"),
    ("ortho", r"ortho"),
]
GROUP_WORDS = [
    ("perio_maintenance", r"perio(?:dontal)? maint"),
    ("srp", r"scaling|root planing|srp"),
    ("exam", r"exam|evaluation"),
    ("prophy", r"prophy|cleaning"),
    ("bitewings", r"bitewing|bwx"),
    ("fmx_pano", r"full mouth|fmx|pano"),
    ("fluoride", r"fluoride"),
    ("sealant", r"sealant"),
    ("crown", r"crown"),
    ("denture", r"denture"),
    ("bridge", r"bridge"),
]
_SPLIT = re.compile(r"^\s*(?P<label>[^:\t]+?)\s*(?::|\t|\.{3,}|\s{3,})\s*(?P<value>\S.*?)\s*$")
_CDT = re.compile(r"\bD\d{4}\b")


def _category(text: str) -> str | None:
    for cat, pattern in CATEGORY_WORDS:
        if re.search(pattern, text, re.I):
            return cat
    return None


def _group(text: str) -> str | None:
    code = _CDT.search(text)
    if code:
        for group, codes in FREQUENCY_GROUPS.items():
            if code.group(0).upper() in codes:
                return group
    for group, pattern in GROUP_WORDS:
        if re.search(pattern, text, re.I):
            return group
    return None


def _yes_no(value: str) -> bool | None:
    if re.match(r"(?i)\s*(yes|y\b|applies|true|required)", value):
        return True
    if re.match(r"(?i)\s*(no\b|n\b|none|does not apply|not applicable|n/a|false|not required)", value):
        return False
    return None


def _months(value: str) -> int | None:
    if re.match(r"(?i)\s*(none|no\b|0\b|n/a|waived|not applicable)", value):
        return 0
    m = re.search(r"(?i)(\d+)\s*(month|mo\b|year|yr)", value)
    if not m:
        return None
    n = int(m.group(1))
    return n * 12 if m.group(2).lower().startswith(("year", "yr")) else n


def _money(value: str) -> float | None:
    m = re.search(r"\$\s*([\d,]+(?:\.\d{1,2})?)", value) or re.match(r"\s*([\d,]+(?:\.\d{1,2})?)\s*$", value)
    return float(m.group(1).replace(",", "")) if m else None


def _percent(value: str) -> int | None:
    m = re.search(r"(\d{1,3})\s*%", value)
    return int(m.group(1)) if m else None


def _frequency(value: str) -> dict | None:
    rule: dict = {}
    text = value.lower()
    m = (re.search(r"(\d+)\s*(?:x|times?|per|every|in|visits? per|/)?\s*(?:per|every|in|/)\s*(\d+)\s*(month|year)", text)
         or re.search(r"(once|one|twice|two)\s+(?:per|every|in)\s+(\d+)\s*(month|year)", text))
    if m:
        count = {"once": 1, "one": 1, "twice": 2, "two": 2}.get(m.group(1), None) or int(m.group(1))
        span = int(m.group(2)) * (12 if m.group(3) == "year" else 1)
        rule = {"count": count, "period": "months", "months": span}
    else:
        m = (re.search(r"(\d+)\s*(?:x|times?)?\s*(?:per|every|a|/)\s*(calendar year|benefit year|plan year|year|lifetime)", text)
             or re.search(r"(once|one|twice|two)\s+(?:per|every|a)\s+(calendar year|benefit year|plan year|year|lifetime)", text))
        if m:
            count = {"once": 1, "one": 1, "twice": 2, "two": 2}.get(m.group(1), None) or int(m.group(1))
            period = {"calendar year": "calendar_year", "year": "calendar_year", "benefit year": "benefit_year",
                      "plan year": "benefit_year", "lifetime": "lifetime"}[m.group(2)]
            rule = {"count": count, "period": period}
    if not rule:
        return None
    age = re.search(r"(?:to|through|thru|under|up to|until)\s+age\s+(\d{1,2})", text)
    if age:
        rule["age_max"] = int(age.group(1))
    return rule


def _date(value: str) -> str | None:
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2))).date().isoformat()
        except ValueError:
            return None
    m = re.search(r"\d{4}-\d{2}-\d{2}", value)
    return m.group(0) if m else None


class MockExtractor:
    external = False

    def extract(self, text: str, target_fields: list[str]) -> list[ExtractedField]:
        found: dict[str, ExtractedField] = {}
        heading = ""

        def emit(path: str, value, confidence: float, snippet: str) -> None:
            if value is None or path in found:
                return
            if target_fields and path not in target_fields:
                return
            found[path] = ExtractedField(path, value, confidence, snippet.strip())

        for raw in text.splitlines():
            line = raw.rstrip()
            if not line.strip():
                continue
            match = _SPLIT.match(line)
            if not match:
                heading = line.strip().strip(":").strip()
                continue
            label, value = match.group("label"), match.group("value")
            context = f"{heading} {label}".lower()
            snippet = f"{heading}: {line.strip()}" if heading else line.strip()
            direct = 0.95 if heading else 0.9

            if "waiting" in context:
                cat = _category(label) or _category(heading)
                if cat:
                    emit(f"waiting_period.{cat}", _months(value), direct, snippet)
            elif "missing tooth" in context:
                emit("missing_tooth_clause", _yes_no(value), direct, snippet)
            elif "downgrade" in context or "alternate benefit" in context:
                answer = _yes_no(value)
                if re.search(r"composite|posterior|filling|amalgam", context):
                    emit("downgrade.posterior_composite", answer, direct, snippet)
                elif re.search(r"crown|porcelain|molar", context):
                    emit("downgrade.porcelain_crown_molar", answer, direct, snippet)
            elif re.search(r"pre-?auth|pre-?determination|prior auth", context):
                if re.match(r"(?i)\s*(none|no\b|not required|n/a)", value):
                    emit("preauth.categories", [], direct, snippet)
                else:
                    cats = sorted({cat for cat, pattern in CATEGORY_WORDS if re.search(pattern, value, re.I)})
                    if cats:
                        emit("preauth.categories", cats, direct, snippet)
            elif re.search(r"last (?:service|visit|date)|history|date of last", context):
                code = _CDT.search(label)
                if code:
                    emit(f"last_service.{code.group(0).upper()}", _date(value), direct, snippet)
            elif re.search(r"frequenc|limitation", context):
                group = _group(label)
                if group:
                    emit(f"frequency.{group}", _frequency(value), direct, snippet)
            elif "ortho" in context and re.search(r"lifetime|maximum|max\b", context):
                key = "ortho.remaining" if "remaining" in context else "ortho.used" if "used" in context else "ortho.lifetime_max"
                emit(key, _money(value), direct, snippet)
            elif "ortho" in context and "age" in context:
                m = re.search(r"\d{1,2}", value)
                emit("ortho.age_limit", int(m.group(0)) if m else None, direct, snippet)
            elif re.search(r"coinsurance|plan pays|covered at|coverage %|benefit %", context) and _percent(value) is not None:
                cat = _category(label)
                if cat:
                    emit(f"coinsurance.{cat}", _percent(value), direct, snippet)
            elif re.search(r"annual max|calendar year max|maximum", context) and "ortho" not in context:
                if "remaining" in context:
                    emit("annual_max.remaining", _money(value), direct, snippet)
                elif "used" in context:
                    emit("annual_max.used", _money(value), direct, snippet)
                else:
                    emit("annual_max.amount", _money(value), direct, snippet)
            elif "deductible" in context:
                who = "family" if "family" in context else "individual"
                kind = "remaining" if "remaining" in context else "met" if re.search(r"\bmet\b|satisfied", context) else "amount"
                emit(f"deductible.{who}.{kind}", _money(value), direct, snippet)
        return list(found.values())
