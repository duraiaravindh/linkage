"""
Precision check via cross-signal agreement.

APN is exact, so APN-matched permits act as ground truth: for any permit where
APN AND another signal both fire, we check whether the other signal picked the
SAME parcel. That yields a real precision estimate per signal. We then measure
the "Address + Geo agree" decision rule on the permits APN missed.

Each signal returns the matched parcel's CANONICAL APN (or None), so parcels are
compared at the same 10-digit granularity. Offline, single streaming pass.

Run from project root:
  python -m scripts.run_precision_check
"""

import os
import sys
import time
import math
from collections import defaultdict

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
    print("Building indexes (apn / address / legal / geo, APN-tagged) ...")
    parcels = read_parcels(PARCEL_COLS)

    by_apn = set()
    by_block = defaultdict(list)        # (zip5,num) -> [(name, canon_apn)]
    by_subdiv = defaultdict(list)       # key -> [(canon_apn, comp)]
    by_kl = defaultdict(list)           # (key,lot) -> [(canon_apn, comp)]
    glats, glons, gapns = [], [], []

    for rec in parcels.to_dict("records"):
        capn = canonical_apn(rec.get("ParcelNumberAlternate"))
        if capn:
            by_apn.add(capn)
        num, name = _norm_addr(rec.get("PropertyAddressFull"))
        if num:
            by_block[(s(rec.get("PropertyAddressZIP"))[:5], num)].append((name, capn))
        comp = components_from_parts(
            subdivision=s(rec.get("LegalSubdivision")), block=s(rec.get("LegalBlock1")),
            lot=s(rec.get("LegalLotNumber1")), section=s(rec.get("LegalSection")),
            phase=s(rec.get("LegalPhase")), unit=s(rec.get("LegalUnit")))
        if comp["subdivision_key"]:
            by_subdiv[comp["subdivision_key"]].append((capn, comp))
            for lot in comp["lots"]:
                by_kl[(comp["subdivision_key"], lot)].append((capn, comp))
        try:
            glats.append(float(s(rec.get("PropertyLatitude"))))
            glons.append(float(s(rec.get("PropertyLongitude"))))
            gapns.append(capn)
        except ValueError:
            pass

    glats = np.array(glats); glons = np.array(glons)
    lat0 = float(np.median(glats))
    mlon = 111_320.0 * math.cos(math.radians(lat0))
    px = glons * mlon
    py = glats * M_PER_DEG_LAT
    grid = defaultdict(list)
    for i in range(len(px)):
        grid[(int(px[i] // GEO_THRESHOLD_M), int(py[i] // GEO_THRESHOLD_M))].append(i)

    print(f"  indexed in {time.time()-t:.0f}s")
    return dict(by_apn=by_apn, by_block=by_block, by_subdiv=by_subdiv, by_kl=by_kl,
                keys=list(by_subdiv.keys()), px=px, py=py, gapns=gapns, grid=grid, mlon=mlon)


def main():
    t0 = time.time()
    ix = build_indexes()
    by_apn, by_block = ix["by_apn"], ix["by_block"]
    by_subdiv, by_kl, keys = ix["by_subdiv"], ix["by_kl"], ix["keys"]
    px, py, gapns, grid, mlon = ix["px"], ix["py"], ix["gapns"], ix["grid"], ix["mlon"]

    addr_cache, legal_cache, geo_cache, rkey_cache = {}, {}, {}, {}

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

    def addr_apn(zip5, num, name):
        if not num:
            return None
        ck = (zip5, num, name)
        if ck in addr_cache:
            return addr_cache[ck]
        best_r, best_apn = 0, None
        for cand_name, capn in by_block.get((zip5, num), ()):
            r = fuzz.token_sort_ratio(name, cand_name)
            if r > best_r:
                best_r, best_apn = r, capn
        res = best_apn if best_r >= ADDR_NAME_THRESHOLD else None
        addr_cache[ck] = res
        return res

    def legal_apn(text):
        if text in legal_cache:
            return legal_cache[text]
        comp = parse_legal(text)
        rk = resolve_key(comp["subdivision_key"])
        cands = []
        if rk:
            if comp["lots"]:
                seen = set()
                for lot in comp["lots"]:
                    for tup in by_kl.get((rk, lot), ()):
                        if id(tup) not in seen:
                            seen.add(id(tup)); cands.append(tup)
            else:
                cands = by_subdiv.get(rk, [])
        best_s, best_apn = 0, None
        for capn, c in cands:
            sc = match_legal(comp, c)["score"]
            if sc > best_s:
                best_s, best_apn = sc, capn
        res = best_apn if best_s >= LEGAL_MIN_SCORE else None
        legal_cache[text] = res
        return res

    def geo_apn(la, lo):
        ck = (la, lo)
        if ck in geo_cache:
            return geo_cache[ck]
        qx, qy = lo * mlon, la * M_PER_DEG_LAT
        gx, gy = int(qx // GEO_THRESHOLD_M), int(qy // GEO_THRESHOLD_M)
        best_d, best_apn = float("inf"), None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(qx - px[i], qy - py[i])
                    if d < best_d:
                        best_d, best_apn = d, gapns[i]
        res = best_apn if best_d <= GEO_THRESHOLD_M else None
        geo_cache[ck] = res
        return res

    # counters
    n = 0
    gold = {"ADDRESS": [0, 0], "LEGAL": [0, 0], "GEO": [0, 0]}   # [both, agree]
    pair = {"ADDR-GEO": [0, 0], "ADDR-LEGAL": [0, 0], "GEO-LEGAL": [0, 0]}
    rule = {"both": 0, "agree": 0, "disagree": 0}   # Address+Geo on APN-missed

    t = time.time()
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        tcad = canonical_apn(rec.get("TCAD ID"))
        a_apn = tcad if (tcad and tcad in by_apn) else None
        num, name = _norm_addr(rec.get("Original Address 1"))
        ad = addr_apn(s(rec.get("Original Zip"))[:5], num, name)
        lg = legal_apn(s(rec.get("Property Legal Description")))
        try:
            ge = geo_apn(float(s(rec.get("Latitude"))), float(s(rec.get("Longitude"))))
        except ValueError:
            ge = None

        # precision vs APN gold
        if a_apn:
            for sig, val in (("ADDRESS", ad), ("LEGAL", lg), ("GEO", ge)):
                if val is not None:
                    gold[sig][0] += 1
                    if val == a_apn:
                        gold[sig][1] += 1

        # pairwise agreement (where both fired)
        for k, x, y in (("ADDR-GEO", ad, ge), ("ADDR-LEGAL", ad, lg), ("GEO-LEGAL", ge, lg)):
            if x is not None and y is not None:
                pair[k][0] += 1
                if x == y:
                    pair[k][1] += 1

        # decision rule: Address + Geo on the APN-missed set
        if a_apn is None and ad is not None and ge is not None:
            rule["both"] += 1
            if ad == ge:
                rule["agree"] += 1
            else:
                rule["disagree"] += 1

        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")

    pct = lambda a, b: round(100 * a / b, 2) if b else 0.0

    print("\n========= PRECISION vs APN ground truth (permits where both fired) =========")
    prec_rows = []
    for sig in ("ADDRESS", "LEGAL", "GEO"):
        both, agree = gold[sig]
        print(f"  {sig:8}: {agree:,}/{both:,} agree with APN  -> precision {pct(agree, both)}%")
        prec_rows.append({"signal": sig, "compared_vs_APN": both, "same_parcel": agree,
                          "precision_pct": pct(agree, both)})

    print("\n========= PAIRWISE AGREEMENT (where both fired) =========")
    pair_rows = []
    for k, (both, agree) in pair.items():
        print(f"  {k:10}: {agree:,}/{both:,} -> {pct(agree, both)}%")
        pair_rows.append({"pair": k, "both_matched": both, "same_parcel": agree,
                          "agreement_pct": pct(agree, both)})

    print("\n========= RULE: Address + Geo on APN-MISSED permits =========")
    print(f"  both fired : {rule['both']:,}")
    print(f"  agree      : {rule['agree']:,}  ({pct(rule['agree'], rule['both'])}%)  <- high-confidence accept")
    print(f"  disagree   : {rule['disagree']:,}  ({pct(rule['disagree'], rule['both'])}%)  <- route to review")
    rule_rows = [
        {"metric": "addr+geo both fired (APN-missed)", "value": rule["both"]},
        {"metric": "agree (same parcel)", "value": rule["agree"]},
        {"metric": "agree_pct", "value": pct(rule["agree"], rule["both"])},
        {"metric": "disagree", "value": rule["disagree"]},
    ]

    out = os.path.join(OUTPUT, "precision_check.xlsx")
    with pd.ExcelWriter(out) as xw:
        pd.DataFrame(prec_rows).to_excel(xw, sheet_name="Precision_vs_APN", index=False)
        pd.DataFrame(pair_rows).to_excel(xw, sheet_name="Pairwise_agreement", index=False)
        pd.DataFrame(rule_rows).to_excel(xw, sheet_name="Rule_AddrGeo_APNmissed", index=False)
    print(f"\nWrote {out}  (runtime {time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
