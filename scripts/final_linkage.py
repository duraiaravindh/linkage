"""
Final Linkage Pipeline  (Permit -> Parcel)
==========================================

Hierarchical, confidence-ordered linkage. Each permit is pushed through the
matching methods strongest-first and STOPS as soon as it links to a parcel:

    1. APN      (confidence 100)  - exact parcel-number key
    2. ADDRESS  (confidence  95)  - normalized street address + fuzzy name
    3. LEGAL    (confidence  90)  - order-independent legal-description match
    4. GEO      (confidence  85)  - coordinate proximity (<= 50 m)

Each stage processes ONLY the permits that the previous stages failed, so the
expensive fuzzy / spatial stages run on a shrinking remainder.

Business rule (county filter)
-----------------------------
Permits whose TCAD ID starts with 'R' belong to Williamson County. The parcel
inventory is Travis County only, so these are pulled out FIRST into a separate
OUT_OF_COUNTY bucket and are EXCLUDED from every coverage calculation. City name
is deliberately NOT used for this decision (some Williamson permits carry
Original City = Austin).

The matching algorithms are reused verbatim from the standalone evaluators
(run_apn_match / run_address_match / run_legal_match / run_geo_match); here they
are refactored into callable `run_*_match(df) -> (matched_df, unmatched_df)`
functions and chained.

Run from project root:
    python -m scripts.final_linkage
"""

from __future__ import annotations

import os
import re
import sys
import math
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd
from rapidfuzz import fuzz, process

from utils.apn import canonical_apn
from utils.legal import (parse_legal, components_from_parts,
                         match_legal as legal_match, SUBDIV_THRESHOLD)
from utils.signal_eval import read_parcels, PERMITS_CSV, OUTPUT, s

# ---------------------------------------------------------------------------
# Column names (must match the input feeds)
# ---------------------------------------------------------------------------

PERMIT_ID_COL = "Permit Num"
PERMIT_APN_COL = "TCAD ID"
PERMIT_ADDR_COL = "Original Address 1"
PERMIT_ZIP_COL = "Original Zip"
PERMIT_LEGAL_COL = "Property Legal Description"
PERMIT_LAT_COL = "Latitude"
PERMIT_LON_COL = "Longitude"

PERMIT_COLS = [PERMIT_ID_COL, PERMIT_APN_COL, PERMIT_ADDR_COL, PERMIT_ZIP_COL,
               PERMIT_LEGAL_COL, PERMIT_LAT_COL, PERMIT_LON_COL]

PARCEL_APN_COL = "ParcelNumberAlternate"   # 14-digit geo id
PARCEL_ACCT_COL = "ParcelNumberRaw"        # 6-digit account number
PARCEL_ADDR_COL = "PropertyAddressFull"
PARCEL_ZIP_COL = "PropertyAddressZIP"
PARCEL_LAT_COL = "PropertyLatitude"
PARCEL_LON_COL = "PropertyLongitude"
PARCEL_LEGAL_COLS = ["LegalDescription", "LegalSubdivision", "LegalBlock1",
                     "LegalLotNumber1", "LegalSection", "LegalPhase", "LegalUnit"]

# ---------------------------------------------------------------------------
# Linkage parameters (identical to the standalone evaluators)
# ---------------------------------------------------------------------------

CONFIDENCE = {"APN": 100, "ADDRESS": 95, "LEGAL": 90, "GEO": 85}

ADDRESS_NAME_THRESHOLD = 88        # token_sort/token_set cutoff for a name match
ADDRESS_NUM_ONLY_THRESHOLD = 95    # stricter cutoff for the number-only fallback
LEGAL_MIN_SCORE = 85               # precise legal match (lot + subdivision agree)
GEO_THRESHOLD_M = 50.0             # nearest parcel must be within this distance
M_PER_DEG_LAT = 110_540.0

# Final matched-record schema (column order is contractual).
MATCHED_COLUMNS = ["PermitID", "ParcelID", "MatchMethod", "Confidence",
                   "MatchScore", "PermitAddress", "ParcelAddress",
                   "PermitLegal", "ParcelLegal"]

# Unmatched / out-of-county rows share the matched schema (so the sheets stack
# cleanly) plus trailing diagnostic fields explaining why they did not link.
DIAGNOSTIC_COLUMNS = ["TCAD_ID", "PermitZip", "Latitude", "Longitude"]
UNMATCHED_COLUMNS = MATCHED_COLUMNS + DIAGNOSTIC_COLUMNS

# Excel hard-caps a sheet at 1,048,576 rows. Detail sheets that would overflow
# are truncated in the workbook and written in full to a companion CSV.
MAX_EXCEL_ROWS = 1_048_575
DETAIL_DIR = os.path.join(OUTPUT, "final_linkage")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def col_or_blank(df: pd.DataFrame, col: str) -> pd.Series:
    """Return df[col] (NaN -> '') or an all-blank Series if the column is absent."""
    if col in df.columns:
        return df[col].fillna("")
    return pd.Series([""] * len(df), index=df.index, dtype=object)


def _matched_frame(rows: list) -> pd.DataFrame:
    """Build a matched DataFrame with the contractual column order."""
    if not rows:
        return pd.DataFrame(columns=MATCHED_COLUMNS)
    return pd.DataFrame(rows, columns=MATCHED_COLUMNS)


def _status_frame(df: pd.DataFrame, method: str) -> pd.DataFrame:
    """Project raw permit rows (unmatched or out-of-county) onto the matched
    schema + diagnostic columns, tagged with `method` (UNMATCHED / OUT_OF_COUNTY).
    Keeps both result sheets column-aligned with Matched so they can be stacked."""
    if df.empty:
        return pd.DataFrame(columns=UNMATCHED_COLUMNS)
    return pd.DataFrame({
        "PermitID": col_or_blank(df, PERMIT_ID_COL).values,
        "ParcelID": "",
        "MatchMethod": method,
        "Confidence": 0,
        "MatchScore": 0,
        "PermitAddress": col_or_blank(df, PERMIT_ADDR_COL).values,
        "ParcelAddress": "",
        "PermitLegal": col_or_blank(df, PERMIT_LEGAL_COL).values,
        "ParcelLegal": "",
        "TCAD_ID": col_or_blank(df, PERMIT_APN_COL).values,
        "PermitZip": col_or_blank(df, PERMIT_ZIP_COL).values,
        "Latitude": col_or_blank(df, PERMIT_LAT_COL).values,
        "Longitude": col_or_blank(df, PERMIT_LON_COL).values,
    }, columns=UNMATCHED_COLUMNS)


# ---------------------------------------------------------------------------
# Stage 1 - APN  (vectorized: it carries ~85% of the volume)
# ---------------------------------------------------------------------------

def _build_apn_index():
    """canonical 10-digit base -> parcel APN, and int(account) -> parcel APN."""
    parcels = read_parcels([PARCEL_APN_COL, PARCEL_ACCT_COL])
    by_apn, by_acct_int = {}, {}
    for rec in parcels.to_dict("records"):
        alt = s(rec.get(PARCEL_APN_COL))
        c = canonical_apn(alt)
        if c:
            by_apn.setdefault(c, alt)
        acct = re.sub(r"\D", "", s(rec.get(PARCEL_ACCT_COL)))
        if acct:
            by_acct_int.setdefault(int(acct), alt)
    return by_apn, by_acct_int


def run_apn_match(df: pd.DataFrame):
    """Exact parcel-number match. Two key paths (geo APN >=10 digits, else
    account number), both confidence 100. Fully vectorized."""
    by_apn, by_acct_int = _build_apn_index()

    tcad = col_or_blank(df, PERMIT_APN_COL).astype(str)
    digits = tcad.str.replace(r"\D", "", regex=True)

    # 10-digit geo-APN path: first 10 digits -> canonical base.
    canon = digits.str.slice(0, 10).where(digits.str.len() >= 10, "")
    parcel = canon.map(by_apn)   # NaN where blank / not found

    # Account-number path (TCAD < 10 digits) on rows still unresolved.
    acct_mask = (digits.str.len() > 0) & (digits.str.len() < 10) & parcel.isna()
    if acct_mask.any():
        parcel.loc[acct_mask] = digits[acct_mask].astype(int).map(by_acct_int)

    matched_mask = parcel.notna()
    m = df[matched_mask]

    matched_df = pd.DataFrame({
        "PermitID": col_or_blank(m, PERMIT_ID_COL).values,
        "ParcelID": parcel[matched_mask].values,
        "MatchMethod": "APN",
        "Confidence": CONFIDENCE["APN"],
        "MatchScore": 100,
        "PermitAddress": col_or_blank(m, PERMIT_ADDR_COL).values,
        "ParcelAddress": "",
        "PermitLegal": col_or_blank(m, PERMIT_LEGAL_COL).values,
        "ParcelLegal": "",
    }, columns=MATCHED_COLUMNS)

    return matched_df, df[~matched_mask].copy()


# ---------------------------------------------------------------------------
# Stage 2 - ADDRESS  (reused from run_address_match.py)
# ---------------------------------------------------------------------------

_UNIT_RE = re.compile(r'\b(?:UNIT|APT|APARTMENT|STE|SUITE|ROOM|RM|LOT)\s+\w+\b', re.I)
_BLDG_RE = re.compile(r'\b(?:BLDG|BUILDING)\s+\w+\b', re.I)
_DIR_RE = re.compile(r'\b(?:NB|SB|EB|WB)\b', re.I)


def _clean_address(addr: str) -> str:
    addr = s(addr).upper()
    addr = _UNIT_RE.sub("", addr)
    addr = _BLDG_RE.sub("", addr)
    addr = _DIR_RE.sub("", addr)
    addr = re.sub(r"\b1/2\b", "", addr)
    addr = re.sub(r"\bHALF\b", "", addr)
    addr = re.sub(r"\bIH\b", "INTERSTATE", addr)
    addr = re.sub(r"\bSVRD\b", "SERVICE ROAD", addr)
    addr = re.sub(r"\bSAINT\b", "ST", addr)            # collapse Saint<->ST both sides
    addr = re.sub(r"\bMC\s+([A-Z])", r"MC\1", addr)    # 'MC CALL' -> 'MCCALL'
    return re.sub(r"\s+", " ", addr).strip()


def _norm_address(addr: str):
    """-> (street_number, STREET_NAME, NORMALIZED_FULL)."""
    from parcel_linkage import normalize_address
    n = normalize_address(_clean_address(addr), state_hint="TX")
    c = n.components
    return s(c.street_number), c.street_name.upper(), n.normalized_address.upper()


def _build_address_index():
    parcels = read_parcels([PARCEL_APN_COL, PARCEL_ADDR_COL, PARCEL_ZIP_COL])
    by_block = defaultdict(list)      # (zip5, num) -> [(name, full, apn)]
    by_num_name = defaultdict(list)   # (num, name) -> [...]
    by_num = defaultdict(list)        # num        -> [...]
    for rec in parcels.to_dict("records"):
        num, name, full = _norm_address(rec.get(PARCEL_ADDR_COL))
        if not num:
            continue
        zip5 = s(rec.get(PARCEL_ZIP_COL))[:5]
        apn = s(rec.get(PARCEL_APN_COL))
        entry = (name, full, apn)
        if zip5:
            by_block[(zip5, num)].append(entry)
        by_num[num].append(entry)
        if name:
            by_num_name[(num, name)].append(entry)
    return by_block, by_num_name, by_num


def _best_address(p_name: str, candidates):
    best_score, best_full, best_apn = 0, "", ""
    for cand_name, cand_full, cand_apn in candidates:
        # token_sort + token_set only (ratio/partial inflate different streets
        # at the same house number into false matches).
        score = max(fuzz.token_sort_ratio(p_name, cand_name),
                    fuzz.token_set_ratio(p_name, cand_name))
        if score > best_score:
            best_score, best_full, best_apn = score, cand_full, cand_apn
    return best_score, best_full, best_apn


def run_address_match(df: pd.DataFrame):
    if df.empty:
        return _matched_frame([]), df.copy()

    by_block, by_num_name, by_num = _build_address_index()
    matched, unmatched_idx = [], []
    index = list(df.index)

    for pos, rec in enumerate(df.to_dict("records")):
        pid = s(rec.get(PERMIT_ID_COL))
        p_num, p_name, p_full = _norm_address(rec.get(PERMIT_ADDR_COL))
        zip5 = s(rec.get(PERMIT_ZIP_COL))[:5]

        best_score, best_addr, best_apn, method = 0, "", "", ""

        # Level 1: ZIP + number block.
        if zip5 and p_num:
            best_score, best_addr, best_apn = _best_address(
                p_name, by_block.get((zip5, p_num), []))
            if best_score >= ADDRESS_NAME_THRESHOLD:
                method = "ZIP+NUM"

        # Level 2: number + street name.
        if not method and best_score < ADDRESS_NAME_THRESHOLD and p_num and p_name:
            sc, addr, apn = _best_address(p_name, by_num_name.get((p_num, p_name), []))
            if sc > best_score:
                best_score, best_addr, best_apn = sc, addr, apn
            if best_score >= ADDRESS_NAME_THRESHOLD:
                method = "NUM+NAME"

        # Level 3: number only (stricter cutoff).
        if not method and best_score < ADDRESS_NAME_THRESHOLD and p_num:
            sc, addr, apn = _best_address(p_name, by_num.get(p_num, []))
            if sc > best_score:
                best_score, best_addr, best_apn = sc, addr, apn
            if best_score >= ADDRESS_NUM_ONLY_THRESHOLD:
                method = "NUM_ONLY"

        if method and best_apn:
            matched.append({
                "PermitID": pid,
                "ParcelID": best_apn,
                "MatchMethod": "ADDRESS",
                "Confidence": CONFIDENCE["ADDRESS"],
                "MatchScore": round(best_score),
                "PermitAddress": p_full,
                "ParcelAddress": best_addr,
                "PermitLegal": s(rec.get(PERMIT_LEGAL_COL)),
                "ParcelLegal": "",
            })
        else:
            unmatched_idx.append(index[pos])

    return _matched_frame(matched), df.loc[unmatched_idx].copy()


# ---------------------------------------------------------------------------
# Stage 3 - LEGAL  (reused from run_legal_match.py)
# ---------------------------------------------------------------------------

def _build_legal_index():
    parcels = read_parcels([PARCEL_APN_COL] + PARCEL_LEGAL_COLS)
    by_subdiv = defaultdict(list)   # key        -> [(apn, text, comp)]
    by_kl = defaultdict(list)       # (key, lot) -> [(apn, text, comp)]
    for rec in parcels.to_dict("records"):
        comp = components_from_parts(
            subdivision=s(rec.get("LegalSubdivision")),
            block=s(rec.get("LegalBlock1")), lot=s(rec.get("LegalLotNumber1")),
            section=s(rec.get("LegalSection")), phase=s(rec.get("LegalPhase")),
            unit=s(rec.get("LegalUnit")))
        key = comp.get("subdivision_key", "")
        if not key:
            continue
        cand = (s(rec.get(PARCEL_APN_COL)), s(rec.get("LegalDescription")), comp)
        by_subdiv[key].append(cand)
        for lot in comp.get("lots", []):
            by_kl[(key, lot)].append(cand)
    return by_subdiv, by_kl


def run_legal_match(df: pd.DataFrame):
    if df.empty:
        return _matched_frame([]), df.copy()

    by_subdiv, by_kl = _build_legal_index()
    keys = list(by_subdiv.keys())
    rkey_cache = {}     # permit subdivision_key -> resolved parcel key
    eval_cache = {}     # legal_text -> (score, parcel_legal, parcel_apn)

    def resolve_key(key):
        if key in rkey_cache:
            return rkey_cache[key]
        rk = key if key in by_subdiv else None
        if rk is None and key:
            hit = process.extractOne(key, keys, scorer=fuzz.token_sort_ratio,
                                     score_cutoff=SUBDIV_THRESHOLD)
            rk = hit[0] if hit else None
        rkey_cache[key] = rk
        return rk

    def evaluate(legal_text):
        cached = eval_cache.get(legal_text)
        if cached is not None:
            return cached
        comp = parse_legal(legal_text)
        rk = resolve_key(comp.get("subdivision_key", ""))
        candidates = []
        if rk:
            if comp.get("lots"):
                seen = set()
                for lot in comp["lots"]:
                    for cand in by_kl.get((rk, lot), ()):
                        if id(cand) not in seen:
                            seen.add(id(cand))
                            candidates.append(cand)
            else:
                candidates = by_subdiv.get(rk, [])
        best_score, best_legal, best_apn = 0, "", ""
        for apn, txt, cand_comp in candidates:
            r = legal_match(comp, cand_comp)
            if r["score"] > best_score:
                best_score, best_legal, best_apn = r["score"], txt, apn
        res = (best_score, best_legal, best_apn)
        eval_cache[legal_text] = res
        return res

    matched, unmatched_idx = [], []
    index = list(df.index)

    for pos, rec in enumerate(df.to_dict("records")):
        pid = s(rec.get(PERMIT_ID_COL))
        legal_text = s(rec.get(PERMIT_LEGAL_COL))
        if not legal_text:
            unmatched_idx.append(index[pos])
            continue

        best_score, best_legal, best_apn = evaluate(legal_text)
        if best_score >= LEGAL_MIN_SCORE and best_apn:
            matched.append({
                "PermitID": pid,
                "ParcelID": best_apn,
                "MatchMethod": "LEGAL",
                "Confidence": CONFIDENCE["LEGAL"],
                "MatchScore": round(best_score),
                "PermitAddress": s(rec.get(PERMIT_ADDR_COL)),
                "ParcelAddress": "",
                "PermitLegal": legal_text,
                "ParcelLegal": best_legal,
            })
        else:
            unmatched_idx.append(index[pos])

    return _matched_frame(matched), df.loc[unmatched_idx].copy()


# ---------------------------------------------------------------------------
# Stage 4 - GEO  (reused from run_geo_match.py)
# ---------------------------------------------------------------------------

def _to_float(v):
    try:
        return float(s(v))
    except (ValueError, TypeError):
        return None


def _build_geo_index():
    parcels = read_parcels([PARCEL_APN_COL, PARCEL_LAT_COL, PARCEL_LON_COL])
    lats, lons, apns = [], [], []
    for rec in parcels.to_dict("records"):
        la, lo = _to_float(rec.get(PARCEL_LAT_COL)), _to_float(rec.get(PARCEL_LON_COL))
        if la is None or lo is None:
            continue
        lats.append(la); lons.append(lo); apns.append(s(rec.get(PARCEL_APN_COL)))
    if not lats:
        return None

    lats = np.array(lats); lons = np.array(lons)
    lat0 = float(np.median(lats))
    m_per_deg_lon = 111_320.0 * math.cos(math.radians(lat0))
    px = lons * m_per_deg_lon
    py = lats * M_PER_DEG_LAT
    apns = np.array(apns, dtype=object)

    grid = defaultdict(list)
    cx = np.floor(px / GEO_THRESHOLD_M).astype(int)
    cy = np.floor(py / GEO_THRESHOLD_M).astype(int)
    for i in range(len(px)):
        grid[(cx[i], cy[i])].append(i)
    return {"px": px, "py": py, "apns": apns, "grid": grid,
            "m_per_deg_lon": m_per_deg_lon}


def run_geo_match(df: pd.DataFrame, geo_index=None):
    if df.empty:
        return _matched_frame([]), df.copy()
    if geo_index is None:
        geo_index = _build_geo_index()
    if geo_index is None:
        return _matched_frame([]), df.copy()

    px, py, apns = geo_index["px"], geo_index["py"], geo_index["apns"]
    grid, m_per_deg_lon = geo_index["grid"], geo_index["m_per_deg_lon"]

    matched, unmatched_idx = [], []
    index = list(df.index)

    for pos, rec in enumerate(df.to_dict("records")):
        pid = s(rec.get(PERMIT_ID_COL))
        la, lo = _to_float(rec.get(PERMIT_LAT_COL)), _to_float(rec.get(PERMIT_LON_COL))
        if la is None or lo is None:
            unmatched_idx.append(index[pos])
            continue

        qx, qy = lo * m_per_deg_lon, la * M_PER_DEG_LAT
        gx, gy = int(qx // GEO_THRESHOLD_M), int(qy // GEO_THRESHOLD_M)
        best_d, best_apn = float("inf"), ""
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(qx - px[i], qy - py[i])
                    if d < best_d:
                        best_d, best_apn = d, apns[i]

        if best_d <= GEO_THRESHOLD_M and best_apn:
            score = round(max(0.0, 100 * (1 - best_d / GEO_THRESHOLD_M)))
            matched.append({
                "PermitID": pid,
                "ParcelID": best_apn,
                "MatchMethod": "GEO",
                "Confidence": CONFIDENCE["GEO"],
                "MatchScore": score,
                "PermitAddress": s(rec.get(PERMIT_ADDR_COL)),
                "ParcelAddress": "",
                "PermitLegal": s(rec.get(PERMIT_LEGAL_COL)),
                "ParcelLegal": "",
            })
        else:
            unmatched_idx.append(index[pos])

    return _matched_frame(matched), df.loc[unmatched_idx].copy()


# ---------------------------------------------------------------------------
# Load + county filter
# ---------------------------------------------------------------------------

def load_permits() -> pd.DataFrame:
    """Stream permits.csv (chunked, str dtype) into a single DataFrame, keeping
    only the columns that are actually present in the feed."""
    header = pd.read_csv(PERMITS_CSV, nrows=0)
    usecols = [c for c in PERMIT_COLS if c in header.columns]
    missing = [c for c in PERMIT_COLS if c not in header.columns]
    if missing:
        print(f"  WARNING: permit columns not found, treated as blank: {missing}")
    chunks = pd.read_csv(PERMITS_CSV, usecols=usecols, dtype=str, chunksize=400_000)
    df = pd.concat(chunks, ignore_index=True)
    return df.where(pd.notnull(df), "")


def split_out_of_county(df: pd.DataFrame):
    """Rule 5: TCAD ID starting with 'R' -> Williamson County. City is ignored.
    Returns (valid_travis_df, out_of_county_df)."""
    tcad = col_or_blank(df, PERMIT_APN_COL).astype(str).str.strip().str.upper()
    is_ooc = tcad.str.startswith("R")
    return df[~is_ooc].copy(), df[is_ooc].copy()


# ---------------------------------------------------------------------------
# Reporting / export
# ---------------------------------------------------------------------------

def _pct(part: int, whole: int) -> float:
    return round(100 * part / whole, 2) if whole else 0.0


def print_report(total, ooc, valid, counts, linked, unmatched):
    line = "=" * 35
    print("\n" + line)
    print("FINAL LINKAGE REPORT")
    print(line)
    print(f"\nTotal Permits               : {total:,}")
    print(f"Out Of County (TCAD 'R')    : {ooc:,}")
    print(f"Valid Travis County Permits : {valid:,}")
    print(f"\nAPN Matched                 : {counts['APN']:,}")
    print(f"APN %                       : {_pct(counts['APN'], valid)}%")
    print(f"\nAddress Matched             : {counts['ADDRESS']:,}")
    print(f"Address %                   : {_pct(counts['ADDRESS'], valid)}%")
    print(f"\nLegal Matched               : {counts['LEGAL']:,}")
    print(f"Legal %                     : {_pct(counts['LEGAL'], valid)}%")
    print(f"\nGeo Matched                 : {counts['GEO']:,}")
    print(f"Geo %                       : {_pct(counts['GEO'], valid)}%")
    print(f"\nTotal Linked                : {linked:,}")
    print(f"Total Unmatched             : {unmatched:,}")
    print(f"Overall Linkage %           : {_pct(linked, valid)}%")
    print(line)


def _summary_rows(total, ooc, valid, counts, linked, unmatched):
    return [
        {"Metric": "Total Permits", "Value": total},
        {"Metric": "Out Of County", "Value": ooc},
        {"Metric": "Valid Travis County Permits", "Value": valid},
        {"Metric": "APN Matched", "Value": counts["APN"]},
        {"Metric": "APN %", "Value": _pct(counts["APN"], valid)},
        {"Metric": "Address Matched", "Value": counts["ADDRESS"]},
        {"Metric": "Address %", "Value": _pct(counts["ADDRESS"], valid)},
        {"Metric": "Legal Matched", "Value": counts["LEGAL"]},
        {"Metric": "Legal %", "Value": _pct(counts["LEGAL"], valid)},
        {"Metric": "Geo Matched", "Value": counts["GEO"]},
        {"Metric": "Geo %", "Value": _pct(counts["GEO"], valid)},
        {"Metric": "Total Linked", "Value": linked},
        {"Metric": "Total Unmatched", "Value": unmatched},
        {"Metric": "Overall Linkage %", "Value": _pct(linked, valid)},
    ]


def _write_sheet(xw, df, sheet_name, csv_path):
    """Always write the full result to a companion CSV (so every category is on
    disk as a flat file), and also write it to an Excel sheet — truncating the
    sheet only if it exceeds Excel's row cap (the CSV still holds everything)."""
    os.makedirs(DETAIL_DIR, exist_ok=True)
    df.to_csv(csv_path, index=False)
    if len(df) > MAX_EXCEL_ROWS:
        df.head(MAX_EXCEL_ROWS).to_excel(xw, sheet_name=sheet_name, index=False)
        print(f"  '{sheet_name}': {len(df):,} rows (> Excel cap) — sheet "
              f"truncated to {MAX_EXCEL_ROWS:,}; full data -> {csv_path}")
    else:
        df.to_excel(xw, sheet_name=sheet_name, index=False)
        print(f"  '{sheet_name}': {len(df):,} rows -> {csv_path}")


def write_excel(matched_df, unmatched_df, ooc_df, summary_rows, out_path):
    os.makedirs(OUTPUT, exist_ok=True)
    with pd.ExcelWriter(out_path) as xw:
        _write_sheet(xw, matched_df, "Matched",
                     os.path.join(DETAIL_DIR, "matched.csv"))
        _write_sheet(xw, unmatched_df, "Unmatched",
                     os.path.join(DETAIL_DIR, "unmatched.csv"))
        _write_sheet(xw, ooc_df, "OutOfCounty",
                     os.path.join(DETAIL_DIR, "out_of_county.csv"))
        pd.DataFrame(summary_rows).to_excel(xw, sheet_name="Summary", index=False)
    print(f"\nWrote {out_path}")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def link(permits_df: pd.DataFrame):
    """Run the full hierarchical pipeline on a permits DataFrame.
    Returns (matched_df, unmatched_df, out_of_county_df, counts, valid_count)."""
    total = len(permits_df)
    valid_df, ooc_df = split_out_of_county(permits_df)
    valid = len(valid_df)
    print(f"Total permits        : {total:,}")
    print(f"Out of county (R)    : {len(ooc_df):,}")
    print(f"Valid Travis permits : {valid:,}")

    counts = {"APN": 0, "ADDRESS": 0, "LEGAL": 0, "GEO": 0}
    matched_frames = []
    remaining = valid_df

    stages = [
        ("APN", run_apn_match),
        ("ADDRESS", run_address_match),
        ("LEGAL", run_legal_match),
        ("GEO", run_geo_match),
    ]
    for name, fn in stages:
        t = time.time()
        print(f"\n--- Stage: {name} (on {len(remaining):,} permits) ---")
        matched_df, remaining = fn(remaining)
        counts[name] = len(matched_df)
        if not matched_df.empty:
            matched_frames.append(matched_df)
        print(f"  matched {len(matched_df):,}  ->  {len(remaining):,} remain "
              f"({time.time() - t:.0f}s)")

    matched_all = (pd.concat(matched_frames, ignore_index=True)
                   if matched_frames else _matched_frame([]))
    return matched_all, remaining, ooc_df, counts, valid


def main():
    t0 = time.time()
    print("Loading permits ...")
    permits_df = load_permits()

    matched_df, unmatched_df, ooc_df, counts, valid = link(permits_df)

    total = len(permits_df)
    linked = len(matched_df)
    unmatched = len(unmatched_df)

    print_report(total, len(ooc_df), valid, counts, linked, unmatched)

    # Project unmatched + out-of-county rows onto the clean, matched-aligned schema.
    unmatched_out = _status_frame(unmatched_df, "UNMATCHED")
    ooc_out = _status_frame(ooc_df, "OUT_OF_COUNTY")

    summary_rows = _summary_rows(total, len(ooc_df), valid, counts, linked, unmatched)
    write_excel(matched_df, unmatched_out, ooc_out, summary_rows,
                os.path.join(OUTPUT, "final_linkage.xlsx"))
    print(f"Total runtime: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
