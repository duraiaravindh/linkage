"""
Per-method match diagnostics.

For EACH method (APN, Address, Geo, Legal), classify every permit into either
"matched" or a specific REASON it did not match, with counts. Single streaming
pass. Writes output/match_diagnostics.xlsx (one sheet per method).

Run from project root:
  python -m scripts.run_match_diagnostics
"""

import os
import re
import sys
import time
import math
from collections import defaultdict, Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd
from rapidfuzz import fuzz, process

from utils.apn import canonical_apn
from utils.legal import parse_legal, components_from_parts, match_legal, SUBDIV_THRESHOLD
from parcel_linkage import normalize_address
from utils.signal_eval import read_parcels, iter_permits, s, OUTPUT

ADDR_NAME_THRESHOLD = 88
LEGAL_MIN_SCORE = 85
GEO_THRESHOLD_M = 50.0
M_PER_DEG_LAT = 110_540.0

PARCEL_COLS = ["ParcelNumberAlternate", "ParcelNumberRaw", "PropertyAddressFull",
               "PropertyAddressZIP", "PropertyLatitude", "PropertyLongitude",
               "LegalSubdivision", "LegalBlock1", "LegalLotNumber1",
               "LegalSection", "LegalPhase", "LegalUnit"]
PERMIT_COLS = ["Permit Num", "TCAD ID", "Original Address 1", "Original Zip",
               "Latitude", "Longitude", "Property Legal Description"]


def _norm_addr(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def build_indexes():
    t = time.time()
    print("Building indexes ...")
    parcels = read_parcels(PARCEL_COLS)
    apn_set, acct_set, acct_int = set(), set(), set()
    by_block = defaultdict(list)
    by_subdiv = defaultdict(list)
    by_kl = defaultdict(list)
    glats, glons = [], []
    for rec in parcels.to_dict("records"):
        c = canonical_apn(rec.get("ParcelNumberAlternate"))
        if c:
            apn_set.add(c)
        acct = re.sub(r"\D", "", s(rec.get("ParcelNumberRaw")))
        if acct:
            acct_set.add(acct); acct_int.add(int(acct))
        num, name = _norm_addr(rec.get("PropertyAddressFull"))
        if num:
            by_block[(s(rec.get("PropertyAddressZIP"))[:5], num)].append(name)
        comp = components_from_parts(
            subdivision=s(rec.get("LegalSubdivision")), block=s(rec.get("LegalBlock1")),
            lot=s(rec.get("LegalLotNumber1")), section=s(rec.get("LegalSection")),
            phase=s(rec.get("LegalPhase")), unit=s(rec.get("LegalUnit")))
        if comp["subdivision_key"]:
            by_subdiv[comp["subdivision_key"]].append(comp)
            for lot in comp["lots"]:
                by_kl[(comp["subdivision_key"], lot)].append(comp)
        try:
            glats.append(float(s(rec.get("PropertyLatitude"))))
            glons.append(float(s(rec.get("PropertyLongitude"))))
        except ValueError:
            pass

    glats = np.array(glats); glons = np.array(glons)
    lat0 = float(np.median(glats))
    mlon = 111_320.0 * math.cos(math.radians(lat0))
    px = glons * mlon; py = glats * M_PER_DEG_LAT
    grid = defaultdict(list)
    for i in range(len(px)):
        grid[(int(px[i] // GEO_THRESHOLD_M), int(py[i] // GEO_THRESHOLD_M))].append(i)

    print(f"  done in {time.time()-t:.0f}s")
    return dict(apn=apn_set, acct=acct_set, acct_int=acct_int, by_block=by_block,
                by_subdiv=by_subdiv, by_kl=by_kl, keys=list(by_subdiv.keys()),
                px=px, py=py, grid=grid, mlon=mlon)


def main():
    t0 = time.time()
    ix = build_indexes()
    apn_set, acct_set, acct_int = ix["apn"], ix["acct"], ix["acct_int"]
    by_block, by_subdiv, by_kl, keys = ix["by_block"], ix["by_subdiv"], ix["by_kl"], ix["keys"]
    px, py, grid, mlon = ix["px"], ix["py"], ix["grid"], ix["mlon"]

    addr_cache, legal_cache, geo_cache, rkey_cache = {}, {}, {}, {}

    def apn_reason(raw):
        digits = "" if (raw is None or isinstance(raw, float)) else re.sub(r"\D", "", str(raw))
        if not digits:
            return "no_match: blank TCAD ID"
        if len(digits) >= 10:
            return "matched: geo APN" if canonical_apn(digits) in apn_set \
                else "no_match: parcel absent (geo id not in file)"
        if digits in acct_set or int(digits) in acct_int:
            return "matched: account number"
        return "no_match: parcel absent (account not in file)"

    def addr_reason(zip5, num, name):
        if not num:
            return "no_match: blank / unparseable address"
        if not zip5:
            return "no_match: blank ZIP (cannot block)"
        ck = (zip5, num, name)
        if ck in addr_cache:
            return addr_cache[ck]
        cands = by_block.get((zip5, num))
        if not cands:
            res = "no_match: no parcel at this ZIP+number"
        else:
            best = max(fuzz.token_sort_ratio(name, c) for c in cands)
            res = "matched" if best >= ADDR_NAME_THRESHOLD else "no_match: street name mismatch"
        addr_cache[ck] = res
        return res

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

    def legal_reason(text):
        if not text:
            return "no_match: blank legal description"
        if text in legal_cache:
            return legal_cache[text]
        comp = parse_legal(text)
        key = comp["subdivision_key"]
        if not key:
            res = "no_match: unparseable (no subdivision; metes/abstract/freeform)"
        else:
            rk = resolve_key(key)
            if rk is None:
                res = "no_match: subdivision not in parcels"
            else:
                cands = []
                if comp["lots"]:
                    seen = set()
                    for lot in comp["lots"]:
                        for c in by_kl.get((rk, lot), ()):
                            if id(c) not in seen:
                                seen.add(id(c)); cands.append(c)
                else:
                    cands = by_subdiv.get(rk, [])
                best = max((match_legal(comp, c)["score"] for c in cands), default=0)
                res = "matched" if best >= LEGAL_MIN_SCORE \
                    else "no_match: lot/block mismatch (subdivision found)"
        legal_cache[text] = res
        return res

    def geo_reason(raw_la, raw_lo):
        try:
            la, lo = float(s(raw_la)), float(s(raw_lo))
        except ValueError:
            return "no_match: blank coordinates"
        ck = (la, lo)
        if ck in geo_cache:
            return geo_cache[ck]
        qx, qy = lo * mlon, la * M_PER_DEG_LAT
        gx, gy = int(qx // GEO_THRESHOLD_M), int(qy // GEO_THRESHOLD_M)
        best = float("inf")
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(qx - px[i], qy - py[i])
                    if d < best:
                        best = d
        if best == float("inf"):
            res = "no_match: no parcel near coordinates"
        elif best <= GEO_THRESHOLD_M:
            res = "matched"
        else:
            res = f"no_match: nearest parcel > {GEO_THRESHOLD_M:.0f} m"
        geo_cache[ck] = res
        return res

    counts = {"APN": Counter(), "Address": Counter(), "Geo": Counter(), "Legal": Counter()}
    n = 0
    t = time.time()
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        counts["APN"][apn_reason(rec.get("TCAD ID"))] += 1
        num, name = _norm_addr(rec.get("Original Address 1"))
        counts["Address"][addr_reason(s(rec.get("Original Zip"))[:5], num, name)] += 1
        counts["Geo"][geo_reason(rec.get("Latitude"), rec.get("Longitude"))] += 1
        counts["Legal"][legal_reason(s(rec.get("Property Legal Description")))] += 1
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")

    pct = lambda x: round(100 * x / n, 2)
    out = os.path.join(OUTPUT, "match_diagnostics.xlsx")
    with pd.ExcelWriter(out) as xw:
        for method in ("APN", "Address", "Geo", "Legal"):
            print(f"\n=== {method} ===")
            rows = []
            for reason, c in counts[method].most_common():
                print(f"  {c:>10,} ({pct(c):>5}%)  {reason}")
                rows.append({"reason": reason, "count": c, "pct": pct(c)})
            pd.DataFrame(rows).to_excel(xw, sheet_name=method, index=False)
    print(f"\nWrote {out}  (runtime {time.time()-t0:.0f}s, {n:,} permits)")


if __name__ == "__main__":
    main()
