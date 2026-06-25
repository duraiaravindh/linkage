"""
Rich per-method workbooks: matched parcel<->permit pairs with full detail.

One streaming pass over all permits. For each method (APN, Address, Geo, Legal):

  Matched sheet   - one row per UNIQUE (permit_apn, parcel_apn) pair:
        permit_apn, parcel_apn, address, legal_description, <method detail>, permit_count
        (address + legal are the matched PARCEL's; permit_count = permits on that pair)
  Unmatched sheet - one row per permit that did NOT match (fits one sheet, < 1M):
        permit_apn, permit_address, permit_legal, reason
  Summary sheet   - totals, coverage, unique-pair counts

Output: output/sample_output/{apn,address,geo,legal}_matches.xlsx

Run from project root:
  python -m scripts.run_rich_pairs
"""

import os
import re
import csv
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

ADDR_T, LEGAL_T, GEO_T, M_LAT = 88, 85, 50.0, 110_540.0
OUT_DIR = os.path.join(OUTPUT, "sample_output")
TMP_DIR = os.path.join(OUTPUT, "_tmp_rich")
METHODS = ["apn", "address", "geo", "legal"]

PARCEL_COLS = ["ParcelNumberAlternate", "ParcelNumberRaw", "PropertyAddressFull",
               "PropertyAddressZIP", "PropertyLatitude", "PropertyLongitude",
               "LegalDescription", "LegalSubdivision", "LegalBlock1",
               "LegalLotNumber1", "LegalSection", "LegalPhase", "LegalUnit"]
PERMIT_COLS = ["Permit Num", "TCAD ID", "Original Address 1", "Original Zip",
               "Latitude", "Longitude", "Property Legal Description"]


def _norm(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def build():
    t = time.time()
    print("Indexing parcels (+ detail map) ...")
    parcels = read_parcels(PARCEL_COLS)
    apn_set, acct_set, acct_int = set(), set(), set()
    by_block = defaultdict(list)
    by_subdiv = defaultdict(list)
    by_kl = defaultdict(list)
    glat, glon, gapn = [], [], []
    pdetail = {}                 # parcel_apn -> (address, legal)
    for rec in parcels.to_dict("records"):
        alt = s(rec.get("ParcelNumberAlternate")); c = canonical_apn(alt)
        acct = re.sub(r"\D", "", s(rec.get("ParcelNumberRaw")))
        key = c or acct
        addr_full = s(rec.get("PropertyAddressFull"))
        legal_full = s(rec.get("LegalDescription"))
        if key:
            pdetail.setdefault(key, (addr_full, legal_full))
        if c:
            apn_set.add(c)
        if acct:
            acct_set.add(acct); acct_int.add(int(acct))
        num, name = _norm(addr_full)
        if num:
            by_block[(s(rec.get("PropertyAddressZIP"))[:5], num)].append((name, key))
        comp = components_from_parts(
            subdivision=s(rec.get("LegalSubdivision")), block=s(rec.get("LegalBlock1")),
            lot=s(rec.get("LegalLotNumber1")), section=s(rec.get("LegalSection")),
            phase=s(rec.get("LegalPhase")), unit=s(rec.get("LegalUnit")))
        if comp["subdivision_key"]:
            by_subdiv[comp["subdivision_key"]].append((key, comp))
            for lot in comp["lots"]:
                by_kl[(comp["subdivision_key"], lot)].append((key, comp))
        try:
            glat.append(float(s(rec.get("PropertyLatitude"))))
            glon.append(float(s(rec.get("PropertyLongitude")))); gapn.append(key)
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
            list(by_subdiv.keys()), px, py, gapn, grid, mlon, pdetail)


def main():
    t0 = time.time()
    (apn_set, acct_set, acct_int, by_block, by_subdiv, by_kl, keys,
     px, py, gapn, grid, mlon, pdetail) = build()
    addr_cache, legal_cache, geo_cache, rkey_cache = {}, {}, {}, {}

    def apn_match(raw):
        d = "" if (raw is None or isinstance(raw, float)) else re.sub(r"\D", "", str(raw))
        if not d:
            return None, "blank TCAD ID", ""
        if len(d) >= 10:
            c = canonical_apn(d)
            return (c, "matched", "geo APN") if c in apn_set else (None, "parcel absent (geo id)", "")
        if d in acct_set or int(d) in acct_int:
            return d, "matched", "account"
        return None, "parcel absent (account)", ""

    def addr_match(zip5, num, name):
        if not num:
            return None, "blank/unparseable address", 0
        if not zip5:
            return None, "blank ZIP", 0
        ck = (zip5, num, name)
        if ck in addr_cache:
            return addr_cache[ck]
        cands = by_block.get((zip5, num))
        if not cands:
            res = (None, "no parcel at ZIP+number", 0)
        else:
            best_r, best_a = 0, None
            for cn, ca in cands:
                r = fuzz.token_sort_ratio(name, cn)
                if r > best_r:
                    best_r, best_a = r, ca
            res = (best_a, "matched", round(best_r)) if best_r >= ADDR_T else (None, "street-name mismatch", round(best_r))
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
            return None, "blank legal", 0, ""
        if text in legal_cache:
            return legal_cache[text]
        comp = parse_legal(text)
        key = comp["subdivision_key"]
        if not key:
            res = (None, "unparseable legal", 0, comp["scenario"])
        else:
            rk = resolve_key(key)
            if rk is None:
                res = (None, "subdivision not in parcels", 0, comp["scenario"])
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
                best_s, best_a, best_sc = 0, None, comp["scenario"]
                for ca, c in cands:
                    r = match_legal(comp, c)
                    if r["score"] > best_s:
                        best_s, best_a, best_sc = r["score"], ca, r["scenario"]
                res = (best_a, "matched", best_s, best_sc) if best_s >= LEGAL_T else (None, "lot/block mismatch", best_s, best_sc)
        legal_cache[text] = res
        return res

    def geo_match(raw_la, raw_lo):
        try:
            la, lo = float(s(raw_la)), float(s(raw_lo))
        except ValueError:
            return None, "blank coordinates", ""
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
        if best_d <= GEO_T:
            res = (best_a, "matched", round(best_d, 1))
        else:
            res = (None, "no parcel near coordinates" if best_d == float("inf") else "nearest > 50 m", "")
        geo_cache[ck] = res
        return res

    # matched accumulators: (permit_apn, parcel_apn) -> [count, best_detail]
    macc = {m: defaultdict(lambda: [0, None]) for m in METHODS}
    # unmatched -> streamed to temp CSV (per permit; fits one sheet later)
    os.makedirs(TMP_DIR, exist_ok=True)
    ufiles, uwriters = {}, {}
    for m in METHODS:
        f = open(os.path.join(TMP_DIR, f"{m}_unm.csv"), "w", newline="", encoding="utf-8")
        w = csv.writer(f); w.writerow(["permit_apn", "permit_address", "permit_legal", "reason"])
        ufiles[m], uwriters[m] = f, w

    n = 0
    t = time.time()
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        tcad = "" if (rec.get("TCAD ID") is None or isinstance(rec.get("TCAD ID"), float)) else re.sub(r"\D", "", str(rec.get("TCAD ID")))
        permit_apn = tcad[:10] if len(tcad) >= 10 else tcad
        p_addr = s(rec.get("Original Address 1"))
        p_legal = s(rec.get("Property Legal Description"))
        num, name = _norm(rec.get("Original Address 1"))

        a_apn, a_r, a_meth = apn_match(rec.get("TCAD ID"))
        ad_apn, ad_r, ad_sc = addr_match(s(rec.get("Original Zip"))[:5], num, name)
        ge_apn, ge_r, ge_d = geo_match(rec.get("Latitude"), rec.get("Longitude"))
        lg_apn, lg_r, lg_s, lg_scen = legal_match(p_legal)

        for m, (apn, reason, detail) in (
            ("apn", (a_apn, a_r, a_meth)),
            ("address", (ad_apn, ad_r, ad_sc)),
            ("geo", (ge_apn, ge_r, ge_d)),
            ("legal", (lg_apn, lg_r, (lg_s, lg_scen))),
        ):
            if apn:
                cell = macc[m][(permit_apn, apn)]
                cell[0] += 1
                if cell[1] is None:
                    cell[1] = detail
            else:
                uwriters[m].writerow([permit_apn, p_addr, p_legal, reason])
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")
    for f in ufiles.values():
        f.close()

    # Free the big match indexes + caches before writing (openpyxl is memory
    # hungry; legal is the 4th + largest write and was OOMing otherwise).
    import gc
    del (apn_match, addr_match, resolve_key, legal_match, geo_match,
         by_block, by_subdiv, by_kl, keys, grid, px, py, gapn,
         addr_cache, legal_cache, geo_cache, rkey_cache,
         apn_set, acct_set, acct_int)
    gc.collect()

    # ---- build workbooks ----
    os.makedirs(OUT_DIR, exist_ok=True)
    detail_cols = {"apn": ["match_method"], "address": ["address_score"],
                   "geo": ["distance_m"], "legal": ["legal_score", "scenario"]}
    for m in METHODS:
        rows = []
        for (pa, ca), (cnt, det) in macc[m].items():
            addr, legal = pdetail.get(ca, ("", ""))
            row = {"permit_apn": pa, "parcel_apn": ca, "address": addr,
                   "legal_description": legal, "permit_count": cnt}
            if m == "legal":
                row["legal_score"], row["scenario"] = (det if det else (0, ""))
            elif m == "apn":
                row["match_method"] = det or ""
            elif m == "address":
                row["address_score"] = det
            else:
                row["distance_m"] = det
            rows.append(row)
        cols = ["permit_apn", "parcel_apn", "address", "legal_description"] + detail_cols[m] + ["permit_count"]
        matched_df = pd.DataFrame(rows).reindex(columns=cols).sort_values("permit_count", ascending=False)
        unmatched_df = pd.read_csv(os.path.join(TMP_DIR, f"{m}_unm.csv"), dtype=str).fillna("")
        n_m = int(matched_df["permit_count"].sum()) if len(matched_df) else 0
        summary = pd.DataFrame([
            {"metric": "method", "value": m.upper()},
            {"metric": "total_permits", "value": n},
            {"metric": "matched_permits", "value": n_m},
            {"metric": "unmatched_permits", "value": len(unmatched_df)},
            {"metric": "coverage_pct", "value": round(100 * n_m / n, 2)},
            {"metric": "matched_unique_pairs", "value": len(matched_df)},
        ])
        out = os.path.join(OUT_DIR, f"{m}_matches.xlsx")
        with pd.ExcelWriter(out, engine="openpyxl") as xw:
            summary.to_excel(xw, sheet_name="Summary", index=False)
            matched_df.to_excel(xw, sheet_name="Matched", index=False)
            unmatched_df.to_excel(xw, sheet_name="Unmatched", index=False)
        print(f"  {m}: matched_pairs={len(matched_df):,}, unmatched={len(unmatched_df):,} -> {out}")
        macc[m] = None
        del rows, matched_df, unmatched_df
        gc.collect()

    for f in os.listdir(TMP_DIR):
        os.remove(os.path.join(TMP_DIR, f))
    os.rmdir(TMP_DIR)
    print(f"\nDone ({time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
