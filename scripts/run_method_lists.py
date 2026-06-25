"""
Full per-method match lists over the ENTIRE dataset.

One streaming pass over all permits. For each method (APN, Address, Geo, Legal)
writes a COMPLETE list (every permit, matched or not) to CSV — CSV because the
matched lists (2M+ rows) exceed Excel's 1,048,576-row-per-sheet limit.

Outputs (in output/method_lists/):
  apn_list.csv      address_list.csv      geo_list.csv      legal_list.csv
      columns: permit_id, matched (1/0), parcel_apn, reason
  method_lists_summary.xlsx   - matched/unmatched counts + coverage per method

Run from project root:
  python -m scripts.run_method_lists
"""

import os
import re
import csv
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

ADDR_T, LEGAL_T, GEO_T, M_LAT = 88, 85, 50.0, 110_540.0
LISTS_DIR = os.path.join(OUTPUT, "method_lists")

PARCEL_COLS = ["ParcelNumberAlternate", "ParcelNumberRaw", "PropertyAddressFull",
               "PropertyAddressZIP", "PropertyLatitude", "PropertyLongitude",
               "LegalSubdivision", "LegalBlock1", "LegalLotNumber1",
               "LegalSection", "LegalPhase", "LegalUnit"]
PERMIT_COLS = ["Permit Num", "TCAD ID", "Original Address 1", "Original Zip",
               "Latitude", "Longitude", "Property Legal Description"]


def _norm(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def build_indexes():
    t = time.time()
    print("Indexing parcels ...")
    parcels = read_parcels(PARCEL_COLS)
    apn_set, acct_set, acct_int = set(), set(), set()
    by_block = defaultdict(list)
    by_subdiv = defaultdict(list)
    by_kl = defaultdict(list)
    glat, glon, gapn = [], [], []
    for rec in parcels.to_dict("records"):
        alt = s(rec.get("ParcelNumberAlternate")); c = canonical_apn(alt)
        if c:
            apn_set.add(c)
        acct = re.sub(r"\D", "", s(rec.get("ParcelNumberRaw")))
        if acct:
            acct_set.add(acct); acct_int.add(int(acct))
        num, name = _norm(rec.get("PropertyAddressFull"))
        if num:
            by_block[(s(rec.get("PropertyAddressZIP"))[:5], num)].append((name, c or acct))
        comp = components_from_parts(
            subdivision=s(rec.get("LegalSubdivision")), block=s(rec.get("LegalBlock1")),
            lot=s(rec.get("LegalLotNumber1")), section=s(rec.get("LegalSection")),
            phase=s(rec.get("LegalPhase")), unit=s(rec.get("LegalUnit")))
        if comp["subdivision_key"]:
            by_subdiv[comp["subdivision_key"]].append((c or acct, comp))
            for lot in comp["lots"]:
                by_kl[(comp["subdivision_key"], lot)].append((c or acct, comp))
        try:
            glat.append(float(s(rec.get("PropertyLatitude"))))
            glon.append(float(s(rec.get("PropertyLongitude")))); gapn.append(c or acct)
        except ValueError:
            pass
    glat = np.array(glat); glon = np.array(glon)
    mlon = 111_320.0 * math.cos(math.radians(float(np.median(glat))))
    px, py = glon * mlon, glat * M_LAT
    grid = defaultdict(list)
    for i in range(len(px)):
        grid[(int(px[i] // GEO_T), int(py[i] // GEO_T))].append(i)
    print(f"  done ({time.time()-t:.0f}s)")
    return (apn_set, acct_set, acct_int, by_block, by_subdiv, by_kl,
            list(by_subdiv.keys()), px, py, gapn, grid, mlon)


def main():
    t0 = time.time()
    (apn_set, acct_set, acct_int, by_block, by_subdiv, by_kl, keys,
     px, py, gapn, grid, mlon) = build_indexes()
    addr_cache, legal_cache, geo_cache, rkey_cache = {}, {}, {}, {}

    def apn_match(raw):
        d = "" if (raw is None or isinstance(raw, float)) else re.sub(r"\D", "", str(raw))
        if not d:
            return None, "blank TCAD ID"
        if len(d) >= 10:
            c = canonical_apn(d)
            return (c, "matched: geo APN") if c in apn_set else (None, "parcel absent (geo id)")
        if d in acct_set or int(d) in acct_int:
            return d, "matched: account"
        return None, "parcel absent (account)"

    def addr_match(zip5, num, name):
        if not num:
            return None, "blank/unparseable address"
        if not zip5:
            return None, "blank ZIP"
        ck = (zip5, num, name)
        if ck in addr_cache:
            return addr_cache[ck]
        cands = by_block.get((zip5, num))
        if not cands:
            res = (None, "no parcel at ZIP+number")
        else:
            best_r, best_a = 0, None
            for cn, ca in cands:
                r = fuzz.token_sort_ratio(name, cn)
                if r > best_r:
                    best_r, best_a = r, ca
            res = (best_a, "matched") if best_r >= ADDR_T else (None, "street-name mismatch")
        addr_cache[ck] = res
        return res

    def resolve_key(key):
        if key in rkey_cache:
            return rkey_cache[key]
        rk = key if key in by_subdiv else None
        if rk is None and key:
            hit = process.extractOne(key, keys, scorer=fuzz.token_sort_ratio, score_cutoff=SUBDIV_THRESHOLD)
            rk = hit[0] if hit else None
        rkey_cache[key] = rk
        return rk

    def legal_match(text):
        if not text:
            return None, "blank legal"
        if text in legal_cache:
            return legal_cache[text]
        comp = parse_legal(text)
        key = comp["subdivision_key"]
        if not key:
            res = (None, "unparseable legal")
        else:
            rk = resolve_key(key)
            if rk is None:
                res = (None, "subdivision not in parcels")
            else:
                cands = []
                if comp["lots"]:
                    seen = set()
                    for lot in comp["lots"]:
                        for tup in by_kl.get((rk, lot), ()):
                            if id(tup) not in seen:
                                seen.add(id(tup)); cands.append(tup)
                else:
                    cands = by_subdiv.get(rk, [])
                best_s, best_a = 0, None
                for ca, c in cands:
                    sc = match_legal(comp, c)["score"]
                    if sc > best_s:
                        best_s, best_a = sc, ca
                res = (best_a, "matched") if best_s >= LEGAL_T else (None, "lot/block mismatch")
        legal_cache[text] = res
        return res

    def geo_match(raw_la, raw_lo):
        try:
            la, lo = float(s(raw_la)), float(s(raw_lo))
        except ValueError:
            return None, "blank coordinates"
        ck = (la, lo)
        if ck in geo_cache:
            return geo_cache[ck]
        qx, qy = lo * mlon, la * M_LAT
        gx, gy = int(qx // GEO_T), int(qy // GEO_T)
        best_d, best_a = float("inf"), None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(qx - px[i], qy - py[i])
                    if d < best_d:
                        best_d, best_a = d, gapn[i]
        res = (best_a, "matched") if best_d <= GEO_T else \
            (None, "no parcel near coordinates" if best_d == float("inf") else "nearest > 50 m")
        geo_cache[ck] = res
        return res

    os.makedirs(LISTS_DIR, exist_ok=True)
    files, writers = {}, {}
    for m in ("apn", "address", "geo", "legal"):
        f = open(os.path.join(LISTS_DIR, f"{m}_list.csv"), "w", newline="", encoding="utf-8")
        w = csv.writer(f)
        w.writerow(["permit_id", "matched", "parcel_apn", "reason"])
        files[m], writers[m] = f, w

    counts = {m: Counter() for m in ("apn", "address", "geo", "legal")}
    n = 0
    t = time.time()
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        pid = s(rec.get("Permit Num"))
        num, name = _norm(rec.get("Original Address 1"))
        results = {
            "apn": apn_match(rec.get("TCAD ID")),
            "address": addr_match(s(rec.get("Original Zip"))[:5], num, name),
            "geo": geo_match(rec.get("Latitude"), rec.get("Longitude")),
            "legal": legal_match(s(rec.get("Property Legal Description"))),
        }
        for m, (apn, reason) in results.items():
            hit = 1 if apn else 0
            counts[m]["matched" if hit else "unmatched"] += 1
            writers[m].writerow([pid, hit, apn or "", reason])
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")
    for f in files.values():
        f.close()

    pct = lambda x: round(100 * x / n, 2)
    summary = pd.DataFrame([
        {"method": m.upper(), "matched": counts[m]["matched"],
         "unmatched": counts[m]["unmatched"], "total": n,
         "coverage_pct": pct(counts[m]["matched"])}
        for m in ("apn", "address", "geo", "legal")])
    xlsx = os.path.join(LISTS_DIR, "method_lists_summary.xlsx")
    summary.to_excel(xlsx, index=False, sheet_name="Summary")

    print("\n==== METHOD MATCH SUMMARY ====")
    print(summary.to_string(index=False))
    print(f"\nWrote full lists -> {LISTS_DIR}\\<method>_list.csv  ({n:,} rows each)")
    print(f"Wrote summary    -> {xlsx}")
    print(f"Runtime {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
