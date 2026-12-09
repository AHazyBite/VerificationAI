"""Raw X12 271 -> Stedi-shaped JSON.

Used for 271 responses Open Dental already received through ClaimConnect
(read with the API's Etranss / EtransMessageTexts endpoints). The output has
the same shape as Stedi's real-time eligibility JSON, so the same normalizer
handles both sources.

Only the loops and elements the normalizer reads are mapped. The raw text is
always stored verbatim next to the parsed result.
"""
from __future__ import annotations

EB01_ARRAY = {
    "1": "statuses", "2": "statuses", "3": "statuses", "4": "statuses", "5": "statuses",
    "6": "statuses", "7": "statuses", "8": "statuses",
    "A": "coInsurance", "B": "coPayment", "C": "deductible", "F": "limitations",
    "G": "outOfPocket", "D": "benefitDescription", "R": "otherPayers",
    "V": "cannotProcess", "U": "contactFollowingEntityForInformation",
}
EB01_STATUS = {
    "1": "ACTIVE_COVERAGE", "2": "ACTIVE_FULL_RISK_CAPITATION", "3": "ACTIVE_SERVICES_CAPITATED",
    "4": "ACTIVE_SERVICES_CAPITATED_TO_PRIMARY_CARE_PHYSICIAN", "5": "ACTIVE_PENDING_INVESTIGATION",
    "6": "INACTIVE", "7": "INACTIVE_PENDING_ELIGIBILITY_UPDATE", "8": "INACTIVE_PENDING_INVESTIGATION",
}
COVERAGE_LEVEL = {"IND": "INDIVIDUAL", "FAM": "FAMILY", "EMP": "EMPLOYEE_ONLY", "CHD": "CHILDREN_ONLY",
                  "ESP": "EMPLOYEE_AND_SPOUSE", "ECH": "EMPLOYEE_AND_CHILDREN", "SPO": "SPOUSE_ONLY",
                  "DEP": "DEPENDENTS_ONLY"}
TIME_PERIOD = {"6": "HOUR", "7": "DAY", "21": "YEARS", "22": "SERVICE_YEAR", "23": "CALENDAR_YEAR",
               "24": "YEAR_TO_DATE", "25": "CONTRACT", "26": "EPISODE", "27": "VISIT", "29": "REMAINING",
               "32": "LIFETIME", "33": "LIFETIME_REMAINING", "34": "MONTH", "35": "WEEK"}
NETWORK = {"Y": "IN_NETWORK", "N": "OUT_OF_NETWORK", "W": "IN_AND_OUT_OF_NETWORK"}
QUANTITY = {"VS": "VISITS", "DY": "DAYS", "MN": "MONTHS", "P6": "NUMBER_OF_SERVICES_OR_PROCEDURES",
            "S7": "AGE_HIGH_VALUE", "S8": "AGE_LOW_VALUE", "YY": "YEARS"}
PROCEDURE_SYSTEM = {"AD": "CDT", "HC": "CPT", "CJ": "CPT"}
AUTH = {"Y": "REQUIRED", "N": "NOT_REQUIRED", "U": "UNKNOWN"}
DTP_BENEFIT = {"304": "latestVisit", "348": "benefitBegin", "349": "benefitEnd", "292": "benefit"}
DTP_PERSON = {"346": ("plan", "start"), "347": ("plan", "end"), "356": ("eligibility", "start"),
              "357": ("eligibility", "end"), "291": ("plan", None), "307": ("eligibility", None)}
AAA_DESCRIPTION = {
    "42": "Unable to Respond at Current Time", "71": "Patient Birth Date Does Not Match That for the Patient on the Database",
    "72": "Invalid/Missing Subscriber/Insured ID", "73": "Invalid/Missing Subscriber/Insured Name",
    "75": "Subscriber/Insured Not Found", "79": "Invalid Participant Identification",
    "80": "No Response received - Transaction Terminated",
}
AAA_ACTION = {"C": "Please Correct and Resubmit", "N": "Resubmission Not Allowed",
              "P": "Please Resubmit Original Transaction", "R": "Resubmission Allowed",
              "S": "Do Not Resubmit; Inquiry Initiated to a Third Party",
              "W": "Please Wait 30 Days and Resubmit", "X": "Please Wait 10 Days and Resubmit",
              "Y": "Do Not Resubmit; We Will Hold Your Request and Respond Again Shortly"}


class X12ParseError(ValueError):
    pass


def _iso(d: str) -> str:
    return f"{d[0:4]}-{d[4:6]}-{d[6:8]}" if len(d) >= 8 and d[:8].isdigit() else d


def _date_range(fmt: str, value: str) -> dict:
    if fmt == "RD8" and "-" in value:
        start, end = value.split("-", 1)
        return {"start": _iso(start), "end": _iso(end)}
    return {"start": _iso(value)}


def split_segments(text: str) -> tuple[list[list[str]], str, str]:
    """Return (segments, component separator, repetition separator)."""
    text = text.strip()
    if not text.startswith("ISA") or len(text) < 106:
        raise X12ParseError("not an X12 interchange")
    element_sep = text[3]
    isa = text[:106].split(element_sep)
    if len(isa) < 17:
        raise X12ParseError("malformed ISA segment")
    repetition_sep = isa[11] if isa[11] and not isa[11].isalnum() else "^"
    component_sep = isa[16][0]
    segment_term = text[105]
    segments = []
    for raw in text.split(segment_term):
        raw = raw.strip("\r\n ")
        if raw:
            segments.append(raw.split(element_sep))
    return segments, component_sep, repetition_sep


def parse_271(text: str) -> dict:
    segments, comp, rep = split_segments(text)
    if not any(s[0] == "ST" and len(s) > 1 and s[1] == "271" for s in segments):
        raise X12ParseError("no 271 transaction set found")

    out: dict = {"payer": {"type": "PAYER"}, "plans": [], "errors": [], "warnings": []}
    benefits: dict[str, list] = {}
    person_key = None        # "subscriber" | "dependent"
    level = None             # HL03: 20 source, 21 receiver, 22 subscriber, 23 dependent
    entry: dict | None = None
    in_related_entity = False

    def get(seg: list[str], i: int) -> str:
        return seg[i] if len(seg) > i else ""

    def location() -> str:
        return {"20": "PAYER", "21": "PROVIDER", "22": "SUBSCRIBER", "23": "DEPENDENT"}.get(level or "", "ENVELOPE")

    for seg in segments:
        tag = seg[0]
        if tag == "HL":
            level = get(seg, 3)
            entry = None
            in_related_entity = False
            if level == "22":
                person_key = "subscriber"
                out.setdefault("subscriber", {})
            elif level == "23":
                person_key = "dependent"
                out.setdefault("dependent", {})
        elif tag == "NM1":
            code = get(seg, 1)
            if in_related_entity and entry is not None:
                kind = {"PRP": "PRIMARY_PAYER", "SEP": "SECONDARY_PAYER", "TTP": "TERTIARY_PAYER",
                        "PR": "PAYER", "VN": "VENDOR"}.get(code, code)
                entry.setdefault("relatedEntities", []).append(
                    {"type": kind, "name": {"organization": get(seg, 3)}})
            elif code == "PR":
                out["payer"]["name"] = {"organization": get(seg, 3)}
                if get(seg, 9):
                    out["payerId"] = get(seg, 9)
            elif code == "IL":
                out.setdefault("subscriber", {})["memberId"] = get(seg, 9)
            elif code == "03":
                out.setdefault("dependent", {})
        elif tag == "AAA":
            code = get(seg, 3)
            out["errors"].append({
                "code": code, "description": AAA_DESCRIPTION.get(code, "Request rejected"),
                "followupAction": AAA_ACTION.get(get(seg, 4), get(seg, 4)),
                "location": location() + ("_BENEFITS" if entry is not None else ""),
            })
        elif tag == "REF" and person_key and entry is None:
            info = out[person_key].setdefault("additionalInformation", {})
            qualifier = get(seg, 1)
            if qualifier == "6P":
                info.setdefault("group", {})["number"] = get(seg, 2)
                if get(seg, 3):
                    info["group"]["name"] = get(seg, 3)
            elif qualifier == "18":
                info.setdefault("plan", {})["number"] = get(seg, 2)
                if get(seg, 3):
                    info["plan"]["name"] = get(seg, 3)
        elif tag == "DTP":
            qualifier, fmt, value = get(seg, 1), get(seg, 2), get(seg, 3)
            if entry is not None and not in_related_entity:
                if qualifier in DTP_BENEFIT:
                    name = DTP_BENEFIT[qualifier]
                    dates = entry.setdefault("dates", {})
                    if name in ("benefitBegin", "benefitEnd"):
                        dates.setdefault("benefit", {})["start" if name == "benefitBegin" else "end"] = _iso(value)
                    else:
                        dates[name] = _date_range(fmt, value)
            elif person_key and qualifier in DTP_PERSON:
                key, edge = DTP_PERSON[qualifier]
                dates = out[person_key].setdefault("dates", {})
                if edge is None:
                    dates.setdefault(key, {}).update(_date_range(fmt, value))
                else:
                    dates.setdefault(key, {})[edge] = _iso(value)
        elif tag == "EB":
            in_related_entity = False
            code = get(seg, 1)
            base: dict = {}
            if code in EB01_STATUS:
                base["status"] = EB01_STATUS[code]
            if get(seg, 2):
                base["coverageLevel"] = COVERAGE_LEVEL.get(get(seg, 2), get(seg, 2))
            if get(seg, 5):
                base["planCoverageDescription"] = get(seg, 5)
            if get(seg, 6):
                base["timePeriod"] = TIME_PERIOD.get(get(seg, 6), get(seg, 6))
            if get(seg, 7) != "":
                base["amount"] = get(seg, 7)
            if get(seg, 8) != "":
                base["percent"] = get(seg, 8)
            if get(seg, 9) and get(seg, 10):
                base["quantity"] = {"qualifier": QUANTITY.get(get(seg, 9), get(seg, 9)), "value": get(seg, 10)}
            if get(seg, 11):
                base["priorAuthIndicator"] = AUTH.get(get(seg, 11), get(seg, 11))
            if get(seg, 12):
                base["network"] = {"indicator": NETWORK.get(get(seg, 12), "UNKNOWN")}
            services: list[dict] = []
            composite = get(seg, 13)
            if composite:
                parts = composite.split(comp)
                if len(parts) >= 2:
                    services.append({"system": PROCEDURE_SYSTEM.get(parts[0], parts[0]), "value": parts[1]})
            if not services:
                services = [{"system": "STC", "value": s} for s in get(seg, 3).split(rep) if s]
            array = EB01_ARRAY.get(code, "other")
            # One X12 EB can list several service types; Stedi gives one entry each.
            created = []
            for service in services or [None]:
                item = dict(base)
                if service:
                    item["service"] = service
                benefits.setdefault(array, []).append(item)
                created.append(item)
            entry = _Fanout(created)
        elif tag == "HSD" and entry is not None:
            limit: dict = {"delivery": {}}
            if get(seg, 1) and get(seg, 2):
                limit["delivery"]["quantity"] = {"qualifier": QUANTITY.get(get(seg, 1), get(seg, 1)),
                                                 "value": get(seg, 2)}
            if get(seg, 5):
                limit["delivery"]["period"] = {"qualifier": TIME_PERIOD.get(get(seg, 5), get(seg, 5)),
                                               "value": get(seg, 6) or "1"}
            entry.setdefault("serviceLimits", []).append(limit)
        elif tag == "MSG" and entry is not None:
            entry.setdefault("messages", []).append(get(seg, 1))
        elif tag == "III" and entry is not None and get(seg, 1) == "ZZ":
            pass  # place of service: not used for dental
        elif tag == "LS":
            in_related_entity = True
        elif tag == "LE":
            in_related_entity = False

    plan_name = None
    for person in ("dependent", "subscriber"):
        plan_name = plan_name or out.get(person, {}).get("additionalInformation", {}).get("plan", {}).get("name")
    plan: dict = {"benefits": {k: [e for e in v] for k, v in benefits.items()}}
    if plan_name:
        plan["name"] = plan_name
    if benefits:
        out["plans"].append(plan)
    return out


class _Fanout:
    """Applies follow-on segments (DTP, HSD, MSG) to every entry one EB created."""

    def __init__(self, items: list[dict]):
        self._items = items

    def setdefault(self, key, default):
        results = [item.setdefault(key, _clone(default)) for item in self._items]
        return _Multi(results)


class _Multi:
    def __init__(self, targets: list):
        self._targets = targets

    def append(self, value):
        for t in self._targets:
            t.append(_clone(value))

    def setdefault(self, key, default):
        return _Multi([t.setdefault(key, _clone(default)) for t in self._targets])

    def update(self, value):
        for t in self._targets:
            t.update(_clone(value))

    def __setitem__(self, key, value):
        for t in self._targets:
            t[key] = _clone(value)


def _clone(value):
    if isinstance(value, dict):
        return {k: _clone(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone(v) for v in value]
    return value
