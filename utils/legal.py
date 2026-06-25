"""
Legal-description parsing + matching (single normalized component model).

This is the ONE place legal descriptions are parsed and compared. Free text and
the assessor's structured columns both reduce to the same canonical component
dict, so the legal signal and the assessor index never disagree.

  parse_legal(text)                     -> components  (free text)
  components_from_parts(sub, blk, lot…) -> components  (structured fields)
  parcel_components(row)                -> components  (ATTOM parcel row)
  subdiv_key(name)                      -> canonical subdivision key
  match_legal(a, b)                     -> {scenario, score 0-100, matched, applicable}

Components shape (upper-case strings / sets):
  {
    "scenario": "LOT_BLOCK_SUBDIV" | "LOT_SUBDIV" | "CONDO_UNIT" |
                "ABSTRACT_SURVEY" | "SUBDIV_ONLY" | "FREEFORM",
    "lots": {"6"} | {"1","2"},          # set, handles lists/ranges
    "block": "G",
    "subdivision": "RIVER PLACE",        # qualifiers stripped, upper
    "subdivision_key": "river place",    # canonical comparison key
    "section": "3", "phase": "3",
    "unit": "115", "building": "H",
    "abstract": "340", "survey": "16", "survey_name": "HAMILTON",
    "acres": 0.853, "multi": False,
  }
"""

from __future__ import annotations

import re

from rapidfuzz import fuzz, process

# RapidFuzz token_sort_ratio cutoff for two subdivision keys to count as the
# same subdivision. 90 chosen because, AFTER normalization, true matches are
# almost always exact (100) or differ only by a typo/abbreviation/word-order
# swap (token_sort_ratio still 90-99); genuinely different subdivisions in
# Travis share few tokens and score well below 90, so 90 maximizes recall
# while keeping false merges rare. Tune down to ~85 for noisier feeds.
SUBDIV_THRESHOLD = 90

# Scenario-specific scoring weights (normalized over the fields APPLICABLE to a
# given pair, i.e. present on BOTH sides — see match_legal).
WEIGHTS = {
    "LOT":      {"lot": 40, "block": 25, "subdivision": 25, "secphase": 10},
    "CONDO":    {"unit": 40, "building": 25, "subdivision": 25, "secphase": 10},
    "ABSTRACT": {"abstract": 60, "survey": 30, "acres": 10},
}

# Qualifier / noise tokens dropped from a subdivision before keying.
_SUBDIV_STOP = {
    "ADDN", "ADD", "ADDITION", "SEC", "SECT", "SECTION", "PHS", "PH", "PHASE",
    "AMD", "AMENDED", "REPLAT", "REVISED", "RESUB", "RESUBDIVISION", "REV",
    "FINAL", "PLAT", "SUBD", "SUB", "SUBDIVISION", "THE", "OF", "UNIT", "UNT",
    "BLD", "BLDG", "BLK", "BLOCK", "LOT", "LOTS", "LTS", "LT", "CONDO", "CONDOS",
    "CONDOMINIUM", "CONDOMINIUMS", "PLUS", "INT", "IN", "COMMON", "AREA", "AND",
    "DIV", "DIVISION", "OLT", "OUTLOT", "TR", "TRACT", "PT", "AC", "ACR", "ACRES",
}

# Number words and roman numerals (used only right after a structural keyword).
_NUMWORDS = {
    "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5, "SIX": 6, "SEVEN": 7,
    "EIGHT": 8, "NINE": 9, "TEN": 10, "ELEVEN": 11, "TWELVE": 12,
    "THIRTEEN": 13, "FOURTEEN": 14, "FIFTEEN": 15, "SIXTEEN": 16,
    "SEVENTEEN": 17, "EIGHTEEN": 18, "NINETEEN": 19, "TWENTY": 20,
}
_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7,
          "VIII": 8, "IX": 9, "X": 10, "XI": 11, "XII": 12}

_STRUCT_KW = r"(LOTS?|BLK|BLOCK|SEC|SECT|SECTION|PHS|PHASE|PH|UNIT|UNT|BLD|BLDG)"
# longest-first so VIII matches before V, TWENTY before TWO, etc.
_NUMWORD_ALT = "|".join(sorted(_NUMWORDS, key=len, reverse=True))
_ROMAN_ALT = "|".join(sorted(_ROMAN, key=len, reverse=True))
_RE_NUMWORD = re.compile(rf"\b{_STRUCT_KW}\s+({_NUMWORD_ALT})\b")
_RE_ROMAN = re.compile(rf"\b(SEC|SECT|SECTION|PHS|PHASE|PH)\s+({_ROMAN_ALT})\b")

_RE_LOT = re.compile(r"\bLOTS?\s+([0-9]+[A-Z]?(?:\s*[-&,]\s*[0-9]+[A-Z]?)*|[A-Z])\b")
_RE_BLK = re.compile(r"\b(?:BLK|BLOCK)\s+([0-9A-Z]+)\b")
_RE_SEC = re.compile(r"\bSEC(?:T|TION)?\s+([0-9A-Z]+)\b")
_RE_PHS = re.compile(r"\b(?:PHS|PHASE|PH)\s+([0-9A-Z]+)\b")
_RE_UNT = re.compile(r"\b(?:UNT|UNIT)\s+([0-9A-Z]+)\b")
_RE_BLD = re.compile(r"\b(?:BLD|BLDG)\s+([0-9A-Z]+)\b")
_RE_ABS = re.compile(r"\bABS\s+([0-9]+)\b")
_RE_SUR = re.compile(r"\bSUR\s+([0-9]+)\b")
_RE_ACR = re.compile(r"\b(?:ACR|ACRES)\s+([0-9.]+)\b")
_RE_DIM = re.compile(r"^\s*\d+(\.\d+)?\s*[X×]\s*\d+(\.\d+)?\s*(FT|')?\b", re.I)
_RE_LEADCODE = re.compile(r"^\s*S\d{3,}\s*-\s*", re.I)


def _digitize(s: str) -> str:
    """Convert number words / roman numerals to digits, but ONLY when they
    follow a structural keyword (so subdivision names like FIVE OAKS or
    NORTHWOOD III are left alone)."""
    s = _RE_NUMWORD.sub(lambda m: f"{m.group(1)} {_NUMWORDS[m.group(2)]}", s)
    s = _RE_ROMAN.sub(lambda m: f"{m.group(1)} {_ROMAN[m.group(2)]}", s)
    return s


def _safe_float(raw: str):
    """Pull the first well-formed number out of a possibly-malformed token
    (e.g. '.0.8296' -> 0.8296). Returns None if none found."""
    m = re.search(r"\d+(?:\.\d+)?", raw or "")
    return float(m.group(0)) if m else None


def _expand_lot_set(raw: str) -> set:
    """'1&2' / '3,4,5' / '10-12' / '16A' -> a set of lot tokens."""
    if not raw:
        return set()
    raw = raw.upper().replace(" ", "")
    out = set()
    for part in re.split(r"[&,]", raw):
        m = re.match(r"^(\d+)-(\d+)$", part)
        if m:
            out |= {str(i) for i in range(int(m.group(1)), int(m.group(2)) + 1)}
        elif part:
            out.add(part)
    return out


def subdiv_key(name: str) -> str:
    """Canonical subdivision key: drop qualifiers/noise + digits, lower-case."""
    name = _digitize((name or "").upper())
    toks = [t for t in re.split(r"[^A-Z0-9]+", name)
            if t and t not in _SUBDIV_STOP and not t.isdigit()]
    return " ".join(toks).lower().strip()


def subdiv_ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 100.0
    return fuzz.token_sort_ratio(a, b)


def _scenario(c: dict) -> str:
    if c.get("abstract"):
        return "ABSTRACT_SURVEY"
    if c.get("unit") or c.get("building"):
        return "CONDO_UNIT"
    if c.get("lots") and c.get("block"):
        return "LOT_BLOCK_SUBDIV"
    if c.get("lots"):
        return "LOT_SUBDIV"
    if c.get("subdivision_key"):
        return "SUBDIV_ONLY"
    return "FREEFORM"


def _empty() -> dict:
    return {"lots": set(), "block": "", "subdivision": "", "subdivision_key": "",
            "section": "", "phase": "", "unit": "", "building": "",
            "abstract": "", "survey": "", "survey_name": "", "acres": None,
            "multi": False, "scenario": "FREEFORM"}


def parse_legal(text: str) -> dict:
    """Parse a free-text legal description into canonical components."""
    c = _empty()
    if not isinstance(text, str) or not text.strip():
        return c
    s = " " + _digitize(text.upper().strip()) + " "
    s = _RE_LEADCODE.sub(" ", s)
    s = _RE_DIM.sub(" ", s)

    c["multi"] = (" AND " in s) or ("&" in s) or (";" in s) or len(_RE_LOT.findall(s)) > 1

    def grab(rx):
        m = rx.search(s)
        return m.group(1).strip() if m else ""

    c["lots"] = _expand_lot_set(grab(_RE_LOT))
    c["block"] = grab(_RE_BLK)
    c["section"] = grab(_RE_SEC)
    c["phase"] = grab(_RE_PHS)
    c["unit"] = grab(_RE_UNT)
    c["building"] = grab(_RE_BLD)
    c["abstract"] = grab(_RE_ABS)
    c["survey"] = grab(_RE_SUR)
    c["acres"] = _safe_float(grab(_RE_ACR))

    rest = s
    for rx in (_RE_LOT, _RE_BLK, _RE_SEC, _RE_PHS, _RE_UNT, _RE_BLD,
               _RE_ABS, _RE_SUR, _RE_ACR):
        rest = rx.sub(" ", rest)
    rest = re.sub(r"MH\s+S#\S+|HUD#\s*\S+|SN#?\S+|\(.*?\)|PLUS.*", " ", rest)
    name_toks = [t for t in re.split(r"[^A-Z0-9]+", rest)
                 if t and t not in _SUBDIV_STOP]
    c["subdivision"] = " ".join(name_toks).strip()
    c["subdivision_key"] = subdiv_key(c["subdivision"])
    if c["abstract"] and name_toks:
        c["survey_name"] = name_toks[0]
    c["scenario"] = _scenario(c)
    return c


def components_from_parts(subdivision="", block="", lot="", section="",
                          phase="", unit="", building="") -> dict:
    """Build components from already-structured fields by synthesizing a
    canonical string and reusing parse_legal (single code path)."""
    parts = []
    if lot:
        parts.append(f"LOT {lot}")
    if block:
        parts.append(f"BLK {block}")
    if unit:
        parts.append(f"UNIT {unit}")
    if building:
        parts.append(f"BLD {building}")
    if subdivision:
        parts.append(str(subdivision))
    if section:
        parts.append(f"SEC {section}")
    if phase:
        parts.append(f"PHS {phase}")
    return parse_legal(" ".join(parts))


def parcel_components(row: dict) -> dict:
    """Canonical components from an ATTOM parcel row's STRUCTURED columns,
    falling back to free-text LegalDescription when they're blank."""
    def g(k):
        v = row.get(k)
        return "" if v is None else str(v).strip()

    if not (g("LegalLotNumber1") or g("LegalBlock1") or g("LegalSubdivision")):
        return parse_legal(g("LegalDescription"))
    return components_from_parts(
        subdivision=g("LegalSubdivision"), block=g("LegalBlock1"),
        lot=g("LegalLotNumber1"), section=g("LegalSection"),
        phase=g("LegalPhase"), unit=g("LegalUnit"),
    )


def components_from_legal_dict(legal: dict) -> dict:
    """Components from the assessor in-memory parcel's {subdivision,lot,block}."""
    legal = legal or {}
    return components_from_parts(
        subdivision=legal.get("subdivision", ""),
        block=legal.get("block", ""), lot=legal.get("lot", ""),
        section=legal.get("section", ""), phase=legal.get("phase", ""),
        unit=legal.get("unit", ""), building=legal.get("building", ""),
    )


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def _secphase(c: dict) -> str:
    return c.get("section") or c.get("phase") or ""


def _normalized_score(items) -> tuple:
    """items: list of (weight, applicable, agree). Score is the agreed weight
    over the APPLICABLE weight (fields absent on both sides don't count)."""
    denom = sum(w for w, app, _ in items if app)
    num = sum(w for w, app, ag in items if app and ag)
    return (round(100 * num / denom) if denom else 0), denom


def match_legal(a: dict, b: dict) -> dict:
    """Compare two component dicts. Returns scenario, score 0-100, matched
    flags, and which fields were applicable (present on both sides)."""
    sub_ratio = subdiv_ratio(a.get("subdivision_key", ""), b.get("subdivision_key", ""))
    sub_ok = sub_ratio >= SUBDIV_THRESHOLD

    # Abstract / survey family.
    if a.get("abstract") and b.get("abstract"):
        w = WEIGHTS["ABSTRACT"]
        ab = a["abstract"] == b["abstract"]
        sv = (bool(a.get("survey")) and a.get("survey") == b.get("survey")) or \
             (bool(a.get("survey_name")) and a.get("survey_name") == b.get("survey_name"))
        ac_app = bool(a.get("acres") and b.get("acres"))
        ac = ac_app and abs(a["acres"] - b["acres"]) / max(a["acres"], b["acres"]) <= 0.02
        score, _ = _normalized_score([
            (w["abstract"], True, ab),
            (w["survey"], bool(a.get("survey") or a.get("survey_name")), sv),
            (w["acres"], ac_app, ac)])
        return {"scenario": "ABSTRACT_SURVEY", "score": score,
                "matched": {"abstract": ab, "survey": sv, "acres": bool(ac)},
                "applicable": ["abstract", "survey"] + (["acres"] if ac_app else [])}

    # Condo / unit family.
    if (a.get("unit") or a.get("building")) and (b.get("unit") or b.get("building")):
        w = WEIGHTS["CONDO"]
        unit_app = bool(a.get("unit") and b.get("unit"))
        bld_app = bool(a.get("building") and b.get("building"))
        sub_app = bool(a.get("subdivision_key") and b.get("subdivision_key"))
        sp_app = bool(_secphase(a) and _secphase(b))
        u = unit_app and a["unit"] == b["unit"]
        bl = bld_app and a["building"] == b["building"]
        sp = sp_app and _secphase(a) == _secphase(b)
        score, _ = _normalized_score([
            (w["unit"], unit_app, u), (w["building"], bld_app, bl),
            (w["subdivision"], sub_app, sub_ok), (w["secphase"], sp_app, sp)])
        return {"scenario": "CONDO_UNIT", "score": score,
                "matched": {"unit": u, "building": bl, "subdivision": sub_ok,
                            "secphase": sp},
                "applicable": [n for n, app in
                               (("unit", unit_app), ("building", bld_app),
                                ("subdivision", sub_app), ("secphase", sp_app)) if app]}

    # Lot (+ block) + subdivision family.
    if a.get("lots") and b.get("lots"):
        w = WEIGHTS["LOT"]
        blk_app = bool(a.get("block") and b.get("block"))
        sub_app = bool(a.get("subdivision_key") and b.get("subdivision_key"))
        sp_app = bool(_secphase(a) and _secphase(b))
        lot = bool(a["lots"] & b["lots"])
        blk = blk_app and a["block"] == b["block"]
        sp = sp_app and _secphase(a) == _secphase(b)
        score, _ = _normalized_score([
            (w["lot"], True, lot), (w["block"], blk_app, blk),
            (w["subdivision"], sub_app, sub_ok), (w["secphase"], sp_app, sp)])
        # Block and section/phase are parcel discriminators: if BOTH sides carry
        # one and they DISAGREE, it is a different parcel even when lot +
        # subdivision agree (e.g. MILWOOD SEC 27A LOT 17 BLK E vs SEC 12 LOT 17
        # BLK E). Cap below threshold so these no longer count as matches.
        if (blk_app and not blk) or (sp_app and not sp):
            score = min(score, 70)
        scen = "LOT_BLOCK_SUBDIV" if (a.get("block") or b.get("block")) else "LOT_SUBDIV"
        return {"scenario": scen, "score": score,
                "matched": {"lot": lot, "block": blk, "subdivision": sub_ok,
                            "secphase": sp},
                "applicable": ["lot"] + [n for n, app in
                               (("block", blk_app), ("subdivision", sub_app),
                                ("secphase", sp_app)) if app]}

    # Subdivision-only: weak, capped at 50 (no lot/unit discriminator).
    if a.get("subdivision_key") and b.get("subdivision_key"):
        return {"scenario": "SUBDIV_ONLY", "score": round(min(sub_ratio, 100) * 0.5),
                "matched": {"subdivision": sub_ok}, "applicable": ["subdivision"]}

    return {"scenario": "FREEFORM", "score": 0, "matched": {}, "applicable": []}
