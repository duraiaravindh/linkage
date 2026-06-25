#!/usr/bin/env python3
"""
CRE Parcel Linkage — Address Normalizer
========================================

Rule-based (no LLM, no network) implementation of the address-linkage task:
normalize a messy commercial real-estate address, extract components, generate
match variants for assessor lookups, and score normalization confidence.

Usage
-----
    # Single address (interactive-style flags)
    python parcel_linkage.py --address "4821-4835 N. Westheimer Rd Ste 200, Houston, TX 77027" \
        --source "loan record" --property-type retail --state TX

    # Pipe / batch from a JSON file: [{"address": "...", "source": "...", ...}, ...]
    python parcel_linkage.py --batch addresses.json

    # No args -> runs the built-in demo
    python parcel_linkage.py

Output is strict JSON (one object, or a list for batch mode).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field, asdict
from typing import Optional


# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

# Street-type abbreviation -> canonical expansion.
STREET_TYPES = {
    "rd": "Road", "st": "Street", "blvd": "Boulevard", "ave": "Avenue",
    "av": "Avenue", "dr": "Drive", "ln": "Lane", "ct": "Court",
    "cir": "Circle", "pkwy": "Parkway", "hwy": "Highway", "pl": "Place",
    "ter": "Terrace", "trl": "Trail", "way": "Way", "sq": "Square",
    "plz": "Plaza", "expy": "Expressway", "fwy": "Freeway", "loop": "Loop",
    "pike": "Pike", "row": "Row", "run": "Run", "path": "Path",
    "cv": "Cove", "cove": "Cove", "xing": "Crossing", "trce": "Trace",
    "holw": "Hollow", "psge": "Passage", "vw": "View", "bnd": "Bend",
}

# Directionals.
DIRECTIONALS = {
    "n": "North", "s": "South", "e": "East", "w": "West",
    "ne": "Northeast", "nw": "Northwest", "se": "Southeast", "sw": "Southwest",
}

# Unit/suite designators -> canonical form. Maps to ("Canonical", needs_value).
UNIT_TYPES = {
    "ste": "Suite", "suite": "Suite", "unit": "Unit", "apt": "Apartment",
    "bldg": "Building", "fl": "Floor", "floor": "Floor", "rm": "Room",
    "dept": "Department", "#": "Suite", "no": "Suite",
}

# US state abbreviations (for validation / detection).
US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}

# Reverse maps for producing the abbreviated (legacy) variant.
_EXPANSION_TO_ABBR = {v.lower(): k.upper() for k, v in STREET_TYPES.items()}
_DIR_TO_ABBR = {v.lower(): k.upper() for k, v in DIRECTIONALS.items()}


# ---------------------------------------------------------------------------
# Result container
# ---------------------------------------------------------------------------

@dataclass
class Components:
    street_number: str = ""
    street_name: str = ""
    unit: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""


@dataclass
class LinkageResult:
    normalized_address: str = ""
    components: Components = field(default_factory=Components)
    is_range_address: bool = False
    range_start: str = ""
    range_end: str = ""
    match_variants: list = field(default_factory=list)
    normalization_confidence: int = 0
    flags: list = field(default_factory=list)
    recommended_next_signal: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clean(raw: str) -> str:
    """Collapse whitespace and strip stray punctuation (keep , - # /)."""
    s = raw.strip()
    s = re.sub(r"[^\w\s,\-#/.]", " ", s)   # drop weird symbols
    s = re.sub(r"\.", "", s)               # drop periods (St. -> St)
    s = re.sub(r"\s+", " ", s)             # collapse whitespace
    s = re.sub(r"\s*,\s*", ", ", s)        # tidy commas
    s = re.sub(r",\s*,", ",", s)           # remove empty comma slots
    return s.strip().strip(",").strip()


def _title(word: str) -> str:
    """Title-case a token but keep all-caps acronyms reasonable."""
    return word.capitalize()


def _expand_token(tok: str, is_first: bool, is_last: bool) -> str:
    low = tok.lower()
    if low in DIRECTIONALS:
        return DIRECTIONALS[low]
    if low in STREET_TYPES:
        return STREET_TYPES[low]
    return _title(tok)


def _split_range(number: str):
    """Return (is_range, start, end, normalized_number)."""
    m = re.match(r"^(\d+)\s*[-–]\s*(\d+)$", number)
    if m:
        return True, m.group(1), m.group(2), f"{m.group(1)}-{m.group(2)}"
    return False, "", "", number


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------

def normalize_address(raw_address: str,
                      source: str = "",
                      property_type: str = "",
                      state_hint: str = "") -> LinkageResult:
    res = LinkageResult()
    flags = res.flags

    if not raw_address or not raw_address.strip():
        flags.append("EMPTY_INPUT: no address provided")
        res.recommended_next_signal = "Acquire a raw address string before attempting parcel linkage."
        return res

    input_was_clean = raw_address == _clean(raw_address) and "," in raw_address
    cleaned = _clean(raw_address)

    # ---- Split into comma segments: [street, (city), (state zip)] ----
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]

    street_seg = parts[0] if parts else ""
    city = ""
    state = ""
    zip_code = ""

    # Pull state+zip from the trailing segment(s).
    tail = " ".join(parts[1:]) if len(parts) > 1 else ""
    zip_match = re.search(r"\b(\d{5})(?:-\d{4})?\b", tail)
    if zip_match:
        zip_code = zip_match.group(1)
        tail = tail[:zip_match.start()] + tail[zip_match.end():]

    state_match = re.search(r"\b([A-Za-z]{2})\b\s*$", tail.strip())
    if state_match and state_match.group(1).upper() in US_STATES:
        state = state_match.group(1).upper()
        tail = tail[:state_match.start()].strip()

    city = tail.strip().strip(",").strip()
    if city:
        city = " ".join(_title(w) for w in city.split())

    # Fall back to the state hint if not parsed from the string.
    if not state and state_hint and state_hint.upper() in US_STATES:
        state = state_hint.upper()
        flags.append("STATE_FROM_HINT: state taken from provided State field, not the address string")

    # ---- Parse the street segment ----
    unit = ""
    street_tokens = street_seg.split()

    # Extract unit/suite (e.g. "Ste 200", "# 4", "Suite B").
    unit_idx = None
    for i, tok in enumerate(street_tokens):
        low = tok.lower().lstrip("#")
        bare = tok.lower()
        if bare in UNIT_TYPES or bare.startswith("#"):
            unit_idx = i
            break
    if unit_idx is not None:
        desig_tok = street_tokens[unit_idx]
        rest = street_tokens[unit_idx + 1:]
        if desig_tok.startswith("#"):
            val = desig_tok[1:] or (rest.pop(0) if rest else "")
            unit = f"Suite {val}".strip()
        else:
            canon = UNIT_TYPES.get(desig_tok.lower(), "Suite")
            val = rest.pop(0) if rest else ""
            unit = f"{canon} {val}".strip()
        street_tokens = street_tokens[:unit_idx]

    # Street number (first token).
    street_number = ""
    if street_tokens and re.match(r"^\d+[-–]?\d*$", street_tokens[0]):
        street_number = street_tokens.pop(0)
    else:
        flags.append("NO_STREET_NUMBER: leading street number not found")

    is_range, r_start, r_end, street_number = _split_range(street_number)

    # Expand the remaining street-name tokens.
    expanded = []
    n = len(street_tokens)
    for i, tok in enumerate(street_tokens):
        expanded.append(_expand_token(tok, i == 0, i == n - 1))
    street_name = " ".join(expanded).strip()

    if not street_name:
        flags.append("NO_STREET_NAME: street name could not be parsed")

    # ---- Populate components ----
    res.components = Components(
        street_number=street_number,
        street_name=street_name,
        unit=unit,
        city=city,
        state=state,
        zip=zip_code,
    )
    res.is_range_address = is_range
    res.range_start = r_start
    res.range_end = r_end

    # ---- Build normalized address ----
    res.normalized_address = _build_normalized(res.components)

    # ---- Flags for missing data ----
    if not city:
        flags.append("MISSING_CITY: city not present in input; left blank")
    if not zip_code:
        flags.append("MISSING_ZIP: ZIP not present in input; left blank")
    if not state:
        flags.append("MISSING_STATE: state not present in input; left blank")
    if is_range:
        flags.append(
            f"ADDRESS_RANGE_DETECTED: range spans {r_start}-{r_end}; "
            "multiple parcels likely involved"
        )
        if unit:
            flags.append("RANGE_PARCEL_AMBIGUITY: range combined with a unit/suite increases parcel ambiguity")

    # ---- Match variants ----
    res.match_variants = _build_variants(res.components)

    # ---- Confidence score ----
    res.normalization_confidence = _score(res, input_was_clean)

    # ---- Recommended next signal ----
    res.recommended_next_signal = _recommend(res, property_type)

    return res


def _build_normalized(c: Components) -> str:
    line1 = " ".join(t for t in [c.street_number, c.street_name] if t).strip()
    pieces = [line1]
    if c.unit:
        pieces.append(c.unit)
    if c.city:
        pieces.append(c.city)
    state_zip = " ".join(t for t in [c.state, c.zip] if t).strip()
    out = ", ".join(p for p in pieces if p)
    if state_zip:
        out = f"{out}, {state_zip}" if out else state_zip
    return out.strip()


def _abbreviate(c: Components) -> str:
    """Legacy / assessor-style abbreviated street line."""
    tokens = c.street_name.split()
    abbr = []
    for tok in tokens:
        low = tok.lower()
        if low in _DIR_TO_ABBR:
            abbr.append(_DIR_TO_ABBR[low])
        elif low in _EXPANSION_TO_ABBR:
            abbr.append(_EXPANSION_TO_ABBR[low])
        else:
            abbr.append(tok)
    line = " ".join(t for t in [c.street_number, " ".join(abbr)] if t).strip()
    if c.unit:
        # Abbreviate the unit designator too (Suite -> Ste).
        u = c.unit.replace("Suite", "Ste").replace("Building", "Bldg").replace("Floor", "Fl")
        line = f"{line} {u}"
    return line.strip()


def _build_variants(c: Components) -> list:
    full = _build_normalized(c)

    # Without ZIP.
    no_zip = Components(**{**asdict(c), "zip": ""})
    v_no_zip = _build_normalized(no_zip)

    # Without city + ZIP (county-level).
    no_city_zip = Components(**{**asdict(c), "city": "", "zip": ""})
    v_no_city_zip = _build_normalized(no_city_zip)

    # Abbreviated / legacy form.
    v_abbr = _abbreviate(c)

    return [full, v_no_zip, v_no_city_zip, v_abbr]


def _score(res: LinkageResult, input_was_clean: bool) -> int:
    score = 0
    c = res.components

    # +20 input already clean
    if input_was_clean:
        score += 20

    # +20 city/state/zip present
    if c.city and c.state and c.zip:
        score += 20

    # +20 unambiguous street number
    if c.street_number and not res.is_range_address:
        score += 20

    # +20 no range or suite ambiguity
    if not res.is_range_address and not c.unit:
        score += 20

    # +20 no assumptions used (no hint-based / missing-data flags)
    assumption_flags = {"STATE_FROM_HINT"}
    missing_flags = {"MISSING_CITY", "MISSING_ZIP", "MISSING_STATE",
                     "NO_STREET_NUMBER", "NO_STREET_NAME"}
    flag_codes = {f.split(":")[0] for f in res.flags}
    if not (flag_codes & (assumption_flags | missing_flags)):
        score += 20

    return min(score, 100)


def _recommend(res: LinkageResult, property_type: str) -> str:
    c = res.components

    if not c.street_number or not c.street_name:
        return ("Re-acquire a cleaner source address (geocode the raw string or pull "
                "the legal description) before attempting any assessor match.")

    if res.is_range_address:
        loc = f"the {c.state} " if c.state else "the "
        return (f"Run a parcel-range expansion / multi-parcel lookup against {loc}county "
                "assessor by street name + number range, then reconcile candidates by "
                "owner name and lot dimensions.")

    if not c.zip and not c.city:
        return ("Run a geocoding signal (e.g. Census/Google geocoder) to recover city + ZIP, "
                "then re-attempt the exact-match variant.")

    if not c.zip:
        return ("Run a ZIP-append signal (USPS / geocoder) to complete the address, then "
                "match on the full normalized form.")

    if c.unit:
        return ("Run a building/condo-parcel lookup: match the base street parcel first, "
                "then resolve the unit to a sub-parcel (condo APN) if the assessor maps units.")

    return ("Run the exact-match assessor lookup on the normalized form; if no hit, "
            "fall back to the no-ZIP and county-level (no city+ZIP) variants in order.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _run_one(address, source="", property_type="", state="") -> dict:
    return normalize_address(address, source, property_type, state).to_dict()


def main(argv=None):
    parser = argparse.ArgumentParser(description="CRE parcel-linkage address normalizer")
    parser.add_argument("--address", help="raw address string")
    parser.add_argument("--source", default="", help="source system (loan record / deed of trust / ...)")
    parser.add_argument("--property-type", default="", help="retail / office / industrial / hotel")
    parser.add_argument("--state", default="", help="2-letter state hint")
    parser.add_argument("--batch", help="path to JSON file: list of {address, source, property_type, state}")
    parser.add_argument("--indent", type=int, default=2, help="JSON indent (default 2)")
    args = parser.parse_args(argv)

    if args.batch:
        with open(args.batch, "r", encoding="utf-8") as fh:
            items = json.load(fh)
        results = [
            _run_one(it.get("address", ""), it.get("source", ""),
                     it.get("property_type", ""), it.get("state", ""))
            for it in items
        ]
        print(json.dumps(results, indent=args.indent))
        return

    if args.address:
        print(json.dumps(_run_one(args.address, args.source, args.property_type, args.state),
                         indent=args.indent))
        return

    # ---- Demo mode ----
    demos = [
        ("4821-4835 N. Westheimer Rd Ste 200, Houston, TX 77027", "loan record", "retail", "TX"),
        ("1200 Main St, Dallas, TX 75201", "servicer data", "office", "TX"),
        ("88 W Wacker Dr", "deed of trust", "office", "IL"),
    ]
    out = [_run_one(*d) for d in demos]
    print(json.dumps(out, indent=args.indent))


if __name__ == "__main__":
    main()
