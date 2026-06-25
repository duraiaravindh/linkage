"""
Combined coverage analysis: run ALL four signals (APN, Address, Legal, Geo) over
every permit in a single streaming pass, and report:

  * per-signal coverage (standalone)
  * UNION coverage (matched by at least one signal)
  * INCREMENTAL coverage (what each signal adds beyond APN)
  * the full 16-way combination breakdown (which signal-sets matched)

Writes output/coverage_matrix.xlsx. No orchestrator, no aggregation, offline.

Run from project root:
  python -m scripts.run_coverage_matrix
"""

import os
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

# thresholds (match the standalone scripts)
ADDR_NAME_THRESHOLD = 88
LEGAL_MIN_SCORE = 85
GEO_THRESHOLD_M = 50.0
M_PER_DEG_LAT = 110_540.0

PARCEL_COLS = ["ParcelNumberAlternate", "PropertyAddressFull", "PropertyAddressZIP",
               "PropertyLatitude", "PropertyLongitude", "LegalSubdivision",
               "LegalBlock1", "LegalLotNumber1", "LegalSection", "LegalPhase",
               "LegalUnit"]
PERMIT_COLS = ["Permit Num", "TCAD ID", "Original Address 1", "Original Zip",
               "Latitude", "Longitude", "Property Legal Description"]


def _norm_addr(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def build_indexes():
    t = time.time()
    print("Building APN / Address / Legal / Geo indexes ...")
    parcels = read_parcels(PARCEL_COLS)

    by_apn = set()
    by_block = defaultdict(list)        # (zip5, num) -> [street_name]
    by_subdiv = defaultdict(list)       # key -> [comp]
    by_kl = defaultdict(list)           # (key, lot) -> [comp]
    plats, plons, = [], []

    for rec in parcels.to_dict("records"):
        c = canonical_apn(rec.get("ParcelNumberAlternate"))
        if c:
            by_apn.add(c)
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
            la, lo = float(s(rec.get("PropertyLatitude"))), float(s(rec.get("PropertyLongitude")))
            plats.append(la); plons.append(lo)
        except ValueError:
            pass

    # Geo grid
    plats = np.array(plats); plons = np.array(plons)
    lat0 = float(np.median(plats))
    mlon = 111_320.0 * math.cos(math.radians(lat0))
    px = plons * mlon
    py = plats * M_PER_DEG_LAT
    grid = defaultdict(list)
    for i in range(len(px)):
        grid[(int(px[i] // GEO_THRESHOLD_M), int(py[i] // GEO_THRESHOLD_M))].append(i)

    keys = list(by_subdiv.keys())
    print(f"  parcels indexed in {time.time()-t:.0f}s "
          f"({len(by_apn):,} APNs, {len(by_block):,} addr blocks, "
          f"{len(keys):,} subdivisions, {len(px):,} geocoded)")
    return dict(by_apn=by_apn, by_block=by_block, by_subdiv=by_subdiv, by_kl=by_kl,
                keys=keys, px=px, py=py, grid=grid, mlon=mlon)


def main():
    t0 = time.time()
    ix = build_indexes()
    by_apn, by_block = ix["by_apn"], ix["by_block"]
    by_subdiv, by_kl, keys = ix["by_subdiv"], ix["by_kl"], ix["keys"]
    px, py, grid, mlon = ix["px"], ix["py"], ix["grid"], ix["mlon"]

    # per-signal caches keyed by the relevant raw input (duplicate properties)
    addr_cache, legal_cache, geo_cache = {}, {}, {}
    rkey_cache = {}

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

    def match_addr(zip5, num, name):
        if not num:
            return False
        ck = (zip5, num, name)
        if ck in addr_cache:
            return addr_cache[ck]
        best = 0
        for cand in by_block.get((zip5, num), ()):
            r = fuzz.token_sort_ratio(name, cand)
            if r > best:
                best = r
        res = best >= ADDR_NAME_THRESHOLD
        addr_cache[ck] = res
        return res

    def match_legal_text(text):
        if text in legal_cache:
            return legal_cache[text]
        comp = parse_legal(text)
        rk = resolve_key(comp["subdivision_key"])
        cands = []
        if rk:
            if comp["lots"]:
                seen = set()
                for lot in comp["lots"]:
                    for c in by_kl.get((rk, lot), ()):
                        if id(c) not in seen:
                            seen.add(id(c)); cands.append(c)
            else:
                cands = by_subdiv.get(rk, [])
        best = 0
        for c in cands:
            sc = match_legal(comp, c)["score"]
            if sc > best:
                best = sc
        res = best >= LEGAL_MIN_SCORE
        legal_cache[text] = res
        return res

    def match_geo(la, lo):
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
        res = best <= GEO_THRESHOLD_M
        geo_cache[ck] = res
        return res

    n = 0
    per = Counter()                 # single-signal totals
    combos = Counter()              # frozenset of matched signals -> count
    t = time.time()
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        m = set()
        if canonical_apn(rec.get("TCAD ID")) in by_apn and canonical_apn(rec.get("TCAD ID")):
            m.add("APN")
        num, name = _norm_addr(rec.get("Original Address 1"))
        if match_addr(s(rec.get("Original Zip"))[:5], num, name):
            m.add("ADDRESS")
        if match_legal_text(s(rec.get("Property Legal Description"))):
            m.add("LEGAL")
        try:
            la, lo = float(s(rec.get("Latitude"))), float(s(rec.get("Longitude")))
            if match_geo(la, lo):
                m.add("GEO")
        except ValueError:
            pass

        for sig in m:
            per[sig] += 1
        combos[frozenset(m)] += 1
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")

    # ---- aggregate ----
    union = n - combos[frozenset()]
    pct = lambda x: round(100 * x / n, 2)

    # incremental cumulative union in priority order
    order = ["APN", "ADDRESS", "LEGAL", "GEO"]
    cum, cum_rows = set(), []
    prev = 0
    for sig in order:
        cum.add(sig)
        cnt = sum(c for combo, c in combos.items() if combo & cum)
        cum_rows.append({"added_signal": sig, "cumulative_union": cnt,
                         "cumulative_pct": pct(cnt), "added_vs_prev": cnt - prev})
        prev = cnt

    # rescue beyond APN: among permits APN missed, who catches them
    apn_missed = sum(c for combo, c in combos.items() if "APN" not in combo)
    rescue = {}
    for sig in ("ADDRESS", "LEGAL", "GEO"):
        rescue[sig] = sum(c for combo, c in combos.items()
                          if "APN" not in combo and sig in combo)
    rescue_any = sum(c for combo, c in combos.items()
                     if "APN" not in combo and (combo - {"APN"}))

    print("\n================ COVERAGE MATRIX ================")
    print(f"permits total : {n:,}")
    for sig in order:
        print(f"  {sig:8} standalone : {per[sig]:>9,}  ({pct(per[sig])}%)")
    print(f"  UNION (any)       : {union:>9,}  ({pct(union)}%)")
    print(f"  matched by NONE   : {combos[frozenset()]:>9,}  ({pct(combos[frozenset()])}%)")
    print("\nIncremental union (priority APN->ADDRESS->LEGAL->GEO):")
    for r in cum_rows:
        print(f"  +{r['added_signal']:8} -> {r['cumulative_pct']}%  (+{r['added_vs_prev']:,})")
    print(f"\nAPN missed {apn_missed:,}. Rescued beyond APN by:")
    for sig, c in rescue.items():
        print(f"  {sig:8}: {c:,}")
    print(f"  ANY of the 3: {rescue_any:,}  -> would lift coverage to {pct(union)}%")

    # ---- write workbook ----
    per_rows = [{"signal": sig, "matched": per[sig], "coverage_pct": pct(per[sig])}
                for sig in order]
    per_rows.append({"signal": "UNION(any)", "matched": union, "coverage_pct": pct(union)})
    per_rows.append({"signal": "NONE", "matched": combos[frozenset()],
                     "coverage_pct": pct(combos[frozenset()])})

    combo_rows = sorted(
        ({"signals": "+".join(sorted(k)) or "(none)", "count": v, "pct": pct(v)}
         for k, v in combos.items()), key=lambda r: -r["count"])

    rescue_rows = [{"signal_beyond_APN": k, "rescued": v, "pct_of_total": pct(v)}
                   for k, v in rescue.items()]
    rescue_rows.append({"signal_beyond_APN": "ANY", "rescued": rescue_any,
                        "pct_of_total": pct(rescue_any)})

    out = os.path.join(OUTPUT, "coverage_matrix.xlsx")
    with pd.ExcelWriter(out) as xw:
        pd.DataFrame(per_rows).to_excel(xw, sheet_name="PerSignal_and_Union", index=False)
        pd.DataFrame(cum_rows).to_excel(xw, sheet_name="Incremental", index=False)
        pd.DataFrame(rescue_rows).to_excel(xw, sheet_name="Rescue_beyond_APN", index=False)
        pd.DataFrame(combo_rows).to_excel(xw, sheet_name="Combinations", index=False)
    print(f"\nWrote {out}  (runtime {time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
