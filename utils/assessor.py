"""
Mock assessor database + lookup helpers.

In production this layer would query a real county assessor API / parcel
fabric. Here it is an in-memory fixture so the whole pipeline runs offline.
Every lookup returns the same parcel shape:

    {
        "apn": "...",
        "address": "...",         # normalized
        "street_number": "...",
        "street_name": "...",
        "city": "...", "state": "...", "zip": "...",
        "lat": float, "lon": float,
        "owner": "...",
        "legal": {"subdivision": "...", "lot": "...", "block": "..."},
        "recording": {"instrument": "...", "book": "...", "page": "..."},
        "assessed_value": int,
    }
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from difflib import SequenceMatcher

from rapidfuzz import fuzz, process

from utils.apn import canonical_apn
from utils import legal as _legal


# ---------------------------------------------------------------------------
# Fixture data
# ---------------------------------------------------------------------------

PARCELS = [
    {
        "apn": "DAL-123-456-789",
        "address": "1200 Main Street, Dallas, TX 75201",
        "street_number": "1200", "street_name": "Main Street",
        "city": "Dallas", "state": "TX", "zip": "75201",
        "lat": 32.7790, "lon": -96.7990,
        "owner": "ACME RETAIL HOLDINGS LLC",
        "legal": {"subdivision": "DOWNTOWN ADDITION", "lot": "5", "block": "B"},
        "recording": {"instrument": "2019-00012345", "book": "5521", "page": "210"},
        "assessed_value": 4_200_000,
    },
    {
        "apn": "HAR-077-220-001",
        "address": "4821 North Westheimer Road, Houston, TX 77027",
        "street_number": "4821", "street_name": "North Westheimer Road",
        "city": "Houston", "state": "TX", "zip": "77027",
        "lat": 29.7400, "lon": -95.4600,
        "owner": "WESTHEIMER PLAZA PARTNERS LP",
        "legal": {"subdivision": "WESTHEIMER COMMONS", "lot": "1", "block": "3"},
        "recording": {"instrument": "2021-00099001", "book": "7710", "page": "55"},
        "assessed_value": 6_800_000,
    },
    {
        "apn": "HAR-077-220-002",
        "address": "4835 North Westheimer Road, Houston, TX 77027",
        "street_number": "4835", "street_name": "North Westheimer Road",
        "city": "Houston", "state": "TX", "zip": "77027",
        "lat": 29.7402, "lon": -95.4598,
        "owner": "WESTHEIMER PLAZA PARTNERS LP",
        "legal": {"subdivision": "WESTHEIMER COMMONS", "lot": "2", "block": "3"},
        "recording": {"instrument": "2021-00099002", "book": "7710", "page": "57"},
        "assessed_value": 5_100_000,
    },
    {
        "apn": "COOK-88-WACKER-01",
        "address": "88 West Wacker Drive, Chicago, IL 60601",
        "street_number": "88", "street_name": "West Wacker Drive",
        "city": "Chicago", "state": "IL", "zip": "60601",
        "lat": 41.8868, "lon": -87.6300,
        "owner": "LOOP OFFICE TOWER REIT INC",
        "legal": {"subdivision": "ORIGINAL TOWN OF CHICAGO", "lot": "12", "block": "37"},
        "recording": {"instrument": "2018-00450077", "book": "3301", "page": "880"},
        "assessed_value": 71_000_000,
    },
]

# Index by APN for O(1) get().
_BY_APN = {p["apn"]: p for p in PARCELS}
# Index by canonical (base) APN for cross-source joins (permit <-> parcel).
_BY_CANON_APN = {canonical_apn(p["apn"]): p for p in PARCELS if p.get("apn")}
# Legal index: subdivision_key -> [parcels]. Components live in a side map keyed
# by id(parcel) so the parcel dicts stay JSON-clean (no sets) for output.
_BY_SUBDIV = defaultdict(list)
_LEGAL_COMP = {}


def _index_legal(parcel: dict) -> None:
    """Cache a parcel's canonical legal components and index by subdivision key."""
    comp = _legal.components_from_legal_dict(parcel.get("legal", {}))
    _LEGAL_COMP[id(parcel)] = comp
    if comp["subdivision_key"]:
        _BY_SUBDIV[comp["subdivision_key"]].append(parcel)


for _p in PARCELS:
    _index_legal(_p)


def register_parcel(parcel: dict) -> None:
    """Add a parsed parcel to the in-memory index (used to load real extracts)."""
    PARCELS.append(parcel)
    if parcel.get("apn"):
        _BY_APN[parcel["apn"]] = parcel
        _BY_CANON_APN[parcel.get("apn_canonical") or canonical_apn(parcel["apn"])] = parcel
    _index_legal(parcel)


def reset_parcels() -> None:
    """Clear all parcels (e.g. before loading only a real extract)."""
    PARCELS.clear()
    _BY_APN.clear()
    _BY_CANON_APN.clear()
    _BY_SUBDIV.clear()
    _LEGAL_COMP.clear()


def find_by_apn(apn: str) -> list:
    """Match by canonical APN (handles 14-digit vs 10-digit forms)."""
    p = _BY_CANON_APN.get(canonical_apn(apn))
    return [p] if p else []


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _haversine_m(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance in meters."""
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlam / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def name_ratio(a: str, b: str) -> float:
    """Fuzzy similarity of two entity names after light normalization."""
    def clean(x):
        x = _norm(x)
        # Drop common corporate suffixes / punctuation for comparison.
        x = re.sub(r"[.,]", "", x)
        x = re.sub(r"\b(llc|lp|inc|incorporated|corp|corporation|company|co|reit|partners?|holdings?|trust)\b",
                   "", x)
        return _norm(x)
    return SequenceMatcher(None, clean(a), clean(b)).ratio()


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------

def get(apn: str):
    return _BY_APN.get(apn)


def find_by_address(street_number: str, street_name: str,
                    zip_code: str = "", city: str = "") -> list:
    """Match on street number + name, optionally tightened by ZIP/city."""
    out = []
    sn, st = _norm(street_number), _norm(street_name)
    for p in PARCELS:
        if _norm(p["street_number"]) != sn:
            continue
        if _norm(p["street_name"]) != st:
            continue
        if zip_code and p["zip"] != zip_code:
            continue
        if city and _norm(p["city"]) != _norm(city):
            continue
        out.append(p)
    return out


def find_by_geo(lat: float, lon: float, radius_m: float) -> list:
    """Return parcels within radius, nearest first, annotated with distance."""
    hits = []
    for p in PARCELS:
        d = _haversine_m(lat, lon, p["lat"], p["lon"])
        if d <= radius_m:
            hit = dict(p)
            hit["_distance_m"] = round(d, 1)
            hits.append(hit)
    hits.sort(key=lambda x: x["_distance_m"])
    return hits


def find_by_owner(name: str, min_ratio: float) -> list:
    """Return parcels whose owner fuzzy-matches name, best first."""
    scored = []
    for p in PARCELS:
        r = name_ratio(name, p["owner"])
        if r >= min_ratio:
            hit = dict(p)
            hit["_name_ratio"] = round(r, 3)
            scored.append(hit)
    scored.sort(key=lambda x: x["_name_ratio"], reverse=True)
    return scored


def find_by_legal_components(comp: dict, min_score: int = 60) -> list:
    """Match a parsed legal-component dict against parcels via the subdivision
    index, then score with the unified model. Returns parcels (best first),
    each annotated with `_legal_score` and `_legal_scenario`.

    Candidate search is progressive: subdivision_key -> (fuzzy fallback) ->
    score each candidate (which checks block/lot/section). O(parcels in the
    subdivision), not O(all parcels).
    """
    key = comp.get("subdivision_key", "")
    candidates = list(_BY_SUBDIV.get(key, []))

    # Fuzzy subdivision fallback when the exact key isn't present.
    if not candidates and key and _BY_SUBDIV:
        hit = process.extractOne(key, list(_BY_SUBDIV.keys()),
                                 scorer=fuzz.token_sort_ratio,
                                 score_cutoff=_legal.SUBDIV_THRESHOLD)
        if hit:
            candidates = list(_BY_SUBDIV[hit[0]])

    # Abstract/survey parcels carry no subdivision key -> fall back to a scan.
    if not candidates and comp.get("abstract"):
        candidates = PARCELS

    scored = []
    for p in candidates:
        r = _legal.match_legal(comp, _LEGAL_COMP.get(id(p), {}))
        if r["score"] >= min_score:
            hit = dict(p)
            hit["_legal_score"] = r["score"]
            hit["_legal_scenario"] = r["scenario"]
            hit["_legal_matched"] = r["matched"]
            scored.append((hit, r["score"]))
    scored.sort(key=lambda x: x[1], reverse=True)
    return [h for h, _ in scored]


def find_by_legal(subdivision: str = "", lot: str = "", block: str = "",
                  section: str = "", phase: str = "", unit: str = "",
                  min_score: int = 60) -> list:
    """Backward-compatible entry point: build canonical components from the
    given parts and match through the unified component model + index."""
    comp = _legal.components_from_parts(subdivision=subdivision, block=block,
                                        lot=lot, section=section, phase=phase,
                                        unit=unit)
    return find_by_legal_components(comp, min_score=min_score)


def find_by_recording(instrument: str = "", book: str = "", page: str = "") -> list:
    out = []
    for p in PARCELS:
        rec = p["recording"]
        if instrument and _norm(rec["instrument"]) == _norm(instrument):
            out.append(p)
            continue
        if book and page and _norm(rec["book"]) == _norm(book) and _norm(rec["page"]) == _norm(page):
            out.append(p)
    return out
