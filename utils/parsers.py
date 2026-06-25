"""
Parsers for the raw source feeds.

Both feeds are tab-separated with quoted/blank cells. Rather than depend on
exact column positions (the assessor row has ~200 mostly-blank columns), we
extract the linkage-relevant fields by content pattern, which is robust to
blank-cell miscounts. Permit type/number come from their fixed leading columns.

parse_parcel(tokens)  -> parcel dict in the assessor schema (utils.assessor)
parse_permit(tokens)  -> record dict in the linkage input schema (orchestrator)

`tokens` is the list of non-empty, unquoted cell values for one row.
"""

from __future__ import annotations

import re

from parcel_linkage import normalize_address
from utils.apn import canonical_apn

# Street-suffix set used to recognize a clean situs address token.
_SUFFIX = (r"CV|COVE|CT|DR|RD|ST|LN|BLVD|AVE|WAY|PKWY|TRL|CIR|PL|HWY|"
           r"TER|PASS|BND|XING|TRCE|HOLW|VW|RUN|ROW|SQ|PLZ|LOOP")

_RE_FULL_APN = re.compile(r"^\d{12,16}$")          # 14-digit assessor APN
_RE_BASE_APN = re.compile(r"^\d{10}$")             # 10-digit permit APN
_RE_ADDRESS = re.compile(rf"^\d+\s+[A-Z0-9 ]+\s+({_SUFFIX})$", re.I)
_RE_LEGAL = re.compile(r"\bLOT\s+\w+\s+BLK\b", re.I)
_RE_LEGAL_PARTS = re.compile(r"LOT\s+(\w+)\s+BLK\s+(\w+)\s+(.+)", re.I)
_RE_LAT = re.compile(r"^-?\d{1,2}\.\d{3,}$")
_RE_MONEY = re.compile(r"^\$[\d,]+(?:\.\d+)?$")
_RE_PERSON = re.compile(r"^[A-Z]+(?:\s+[A-Z]+)+(?:\s+[A-Z])?$")


def _find(tokens, pred):
    for t in tokens:
        if pred(t):
            return t
    return ""


def _find_coords(tokens):
    """Return (lat, lon) as floats by scanning for a TX-plausible lat/lon pair."""
    floats = [t for t in tokens if _RE_LAT.match(t)]
    lat = lon = None
    for t in floats:
        v = float(t)
        if 25 <= v <= 37 and lat is None:
            lat = v
        elif -107 <= v <= -93 and lon is None:
            lon = v
    return lat, lon


def _split_legal(legal: str):
    m = _RE_LEGAL_PARTS.search(legal or "")
    if not m:
        return {"lot": "", "block": "", "subdivision": ""}
    return {"lot": m.group(1), "block": m.group(2), "subdivision": m.group(3).strip()}


# ---------------------------------------------------------------------------
# Assessor parcel
# ---------------------------------------------------------------------------

def parse_parcel(tokens: list) -> dict:
    full_apn = _find(tokens, lambda t: bool(_RE_FULL_APN.match(t)))
    address = _find(tokens, lambda t: bool(_RE_ADDRESS.match(t)))
    legal = _find(tokens, lambda t: bool(_RE_LEGAL.search(t)))
    lat, lon = _find_coords(tokens)
    legal_parts = _split_legal(legal)

    # Owner: a person-style name that appears AFTER the legal description, so we
    # don't pick up the street name ("LOVE BIRD") or place names.
    legal_idx = tokens.index(legal) if legal in tokens else 0
    street = (legal_parts.get("subdivision") or "").upper()
    owner = _find(
        tokens[legal_idx + 1:],
        lambda t: bool(_RE_PERSON.match(t)) and t.upper() not in (street,)
                  and t not in ("AUSTIN ROUND ROCK", "NORTHWEST TRAVIS", "LOVE BIRD"),
    )

    # Assessed/market value: total market value is land + improvement, so prefer
    # a candidate that equals the sum of two other distinct candidates (the
    # "total" line). This avoids repeating account ids. Fall back to the max.
    cand = sorted({int(t) for t in tokens if t.isdigit() and 50_000 <= int(t) <= 50_000_000})
    assessed = 0
    totals = [v for v in cand if any(a != b and a + b == v
                                     for a in cand for b in cand if a != v and b != v)]
    if totals:
        assessed = max(totals)
    elif cand:
        assessed = max(cand)

    # Normalize the situs address so it matches normalized permit addresses.
    norm = normalize_address(address, state_hint="TX")
    c = norm.components

    return {
        "apn": full_apn,
        "apn_canonical": canonical_apn(full_apn),
        "address": norm.normalized_address or address,
        "street_number": c.street_number,
        "street_name": c.street_name,
        "city": c.city or "",
        "state": c.state or "TX",
        "zip": c.zip or "",
        "lat": lat, "lon": lon,
        "owner": owner,
        "legal": legal_parts,
        "legal_text": legal,
        "recording": {"instrument": "", "book": "", "page": ""},
        "assessed_value": assessed,
    }


# ---------------------------------------------------------------------------
# Permit (input record)
# ---------------------------------------------------------------------------

def parse_permit(tokens: list) -> dict:
    permit_type = tokens[1] if len(tokens) > 1 else ""
    permit_number = tokens[2] if len(tokens) > 2 else ""

    base_apn = _find(tokens, lambda t: bool(_RE_BASE_APN.match(t)))
    address = _find(tokens, lambda t: bool(_RE_ADDRESS.match(t)))
    legal = _find(tokens, lambda t: bool(_RE_LEGAL.search(t)))
    lat, lon = _find_coords(tokens)

    money = _find(tokens, lambda t: bool(_RE_MONEY.match(t)))
    value = float(money.replace("$", "").replace(",", "")) if money else None

    return {
        "record_id": permit_number or "PERMIT",
        "source": permit_type,
        "apn": base_apn,
        "property_address": address,
        "legal_description": legal,
        "latitude": lat,
        "longitude": lon,
        "subject_value": value,
        "state": "TX",
        "county": "TRAVIS",
    }
