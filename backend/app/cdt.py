"""CDT code knowledge: category, frequency group, required benefit fields."""
from __future__ import annotations

# Explicit overrides first; otherwise the code range decides.
_CATEGORY_OVERRIDES = {
    "D4910": "perio",
    "D2740": "major", "D2750": "major", "D2751": "major", "D2752": "major",
    "D2790": "major", "D2791": "major", "D2792": "major", "D2950": "major",
    "D2954": "major", "D2510": "major", "D2520": "major", "D2530": "major",
    "D2610": "major", "D2620": "major", "D2630": "major", "D2642": "major",
    "D2643": "major", "D2644": "major", "D2962": "major",
    "D9944": "major",
}


def category_for(code: str) -> str | None:
    """CDT code -> benefit category, or None for codes we do not classify."""
    code = code.upper().strip()
    if code in _CATEGORY_OVERRIDES:
        return _CATEGORY_OVERRIDES[code]
    if len(code) != 5 or code[0] != "D" or not code[1:].isdigit():
        return None
    n = int(code[1:])
    if n < 1000:
        return "diagnostic"
    if n < 2000:
        return "preventive"
    if n < 2700:
        return "basic"       # amalgam, composite
    if n < 3000:
        return "major"       # crowns, inlays, onlays
    if n < 4000:
        return "endo"
    if n < 5000:
        return "perio"
    if n < 7000:
        return "prosthodontics"  # dentures, implants, bridges
    if n < 8000:
        return "oral_surgery"
    if n < 9000:
        return "ortho"
    return None              # D9xxx adjunctive: not classified


# Stedi's recommended CDT -> service type code mapping.
CATEGORY_STC = {
    "diagnostic": "23", "preventive": "41", "basic": "25", "endo": "26",
    "perio": "24", "major": "36", "prosthodontics": "39", "oral_surgery": "40",
    "ortho": "38",
}
STC_CATEGORY = {v: k for k, v in CATEGORY_STC.items()}

FREQUENCY_GROUPS: dict[str, set[str]] = {
    "exam": {"D0120", "D0150", "D0180"},
    "prophy": {"D1110", "D1120"},
    "bitewings": {"D0270", "D0272", "D0273", "D0274"},
    "fmx_pano": {"D0210", "D0330"},
    "fluoride": {"D1206", "D1208"},
    "sealant": {"D1351"},
    "perio_maintenance": {"D4910"},
    "srp": {"D4341", "D4342"},
    "crown": {"D2740", "D2750", "D2751", "D2752", "D2790", "D2791", "D2792"},
    "denture": {"D5110", "D5120", "D5130", "D5140", "D5211", "D5212", "D5213", "D5214"},
    "bridge": {"D6240", "D6245", "D6740", "D6750", "D6210", "D6212"},
}


def frequency_group(code: str) -> str | None:
    for group, codes in FREQUENCY_GROUPS.items():
        if code in codes:
            return group
    return None


POSTERIOR_COMPOSITES = {"D2391", "D2392", "D2393", "D2394"}
# What each downgraded code is paid as.
DOWNGRADE_ALTERNATE = {
    "D2391": "D2140", "D2392": "D2150", "D2393": "D2160", "D2394": "D2161",
    "D2740": "D2790", "D2750": "D2790", "D2752": "D2790",
}
PORCELAIN_CROWNS = {"D2740", "D2750", "D2752"}
MOLARS = {"1", "2", "3", "14", "15", "16", "17", "18", "19", "30", "31", "32"}
POSTERIOR = MOLARS | {"4", "5", "12", "13", "20", "21", "28", "29"}


def is_prosthetic_replacing_teeth(code: str) -> bool:
    """Codes a missing tooth clause can deny: dentures, partials, implants, bridges."""
    if len(code) != 5 or not code[1:].isdigit():
        return False
    n = int(code[1:])
    return 5100 <= n <= 5299 or 6000 <= n <= 6199 or 6200 <= n <= 6999


CDT_NAMES = {
    "D0120": "Periodic exam", "D0140": "Limited exam", "D0150": "Comprehensive exam",
    "D0210": "Full mouth x-rays", "D0220": "Periapical x-ray", "D0272": "Bitewings (2)",
    "D0274": "Bitewings (4)", "D0330": "Panoramic x-ray",
    "D1110": "Adult cleaning", "D1120": "Child cleaning", "D1206": "Fluoride varnish",
    "D1208": "Fluoride", "D1351": "Sealant",
    "D2140": "Amalgam, 1 surface", "D2150": "Amalgam, 2 surfaces", "D2160": "Amalgam, 3 surfaces",
    "D2161": "Amalgam, 4+ surfaces",
    "D2330": "Composite, 1 surface, anterior", "D2391": "Composite, 1 surface, posterior",
    "D2392": "Composite, 2 surfaces, posterior", "D2393": "Composite, 3 surfaces, posterior",
    "D2394": "Composite, 4+ surfaces, posterior",
    "D2740": "Crown, porcelain/ceramic", "D2750": "Crown, porcelain fused to high noble",
    "D2790": "Crown, full cast high noble", "D2950": "Core buildup",
    "D3310": "Root canal, anterior", "D3320": "Root canal, premolar", "D3330": "Root canal, molar",
    "D4341": "Scaling and root planing, 4+ teeth", "D4342": "Scaling and root planing, 1-3 teeth",
    "D4910": "Periodontal maintenance",
    "D5110": "Complete denture, upper", "D5213": "Partial denture, upper, cast metal",
    "D6010": "Implant body", "D6240": "Pontic, porcelain fused to high noble",
    "D6750": "Retainer crown, porcelain fused to high noble",
    "D7140": "Extraction, erupted tooth", "D7210": "Surgical extraction",
    "D7240": "Impacted tooth removal, complete bony",
    "D8080": "Comprehensive ortho, adolescent", "D8090": "Comprehensive ortho, adult",
    "D9944": "Occlusal guard, hard",
}


def cdt_name(code: str) -> str:
    return CDT_NAMES.get(code, code)


ALWAYS_REQUIRED = [
    "eligibility.status",
    "annual_max.remaining",
    "deductible.individual.amount",
    "deductible.individual.remaining",
]


def required_fields_for(procedures: list[dict]) -> list[str]:
    """Benefit fields needed to verify these scheduled procedures.

    Only fields relevant to the scheduled codes are required; anything not
    in this list never creates a gap-fill task.
    """
    required: list[str] = list(ALWAYS_REQUIRED)

    def add(path: str) -> None:
        if path not in required:
            required.append(path)

    for proc in procedures:
        code = proc.get("code", "").upper()
        cat = category_for(code)
        if cat is None:
            continue
        add(f"coinsurance.{cat}")
        if cat not in ("diagnostic", "preventive"):
            add(f"waiting_period.{cat}")
        group = frequency_group(code)
        if group:
            add(f"frequency.{group}")
        if code in POSTERIOR_COMPOSITES:
            add("downgrade.posterior_composite")
        if code in PORCELAIN_CROWNS:
            add("downgrade.porcelain_crown_molar")
        if is_prosthetic_replacing_teeth(code):
            add("missing_tooth_clause")
        if cat in ("major", "prosthodontics", "ortho"):
            add("preauth.categories")
        if cat == "ortho":
            add("ortho.lifetime_max")
            add("ortho.remaining")
            add("ortho.age_limit")
    return required
