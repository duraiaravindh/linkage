"""
Permit-to-parcel matching DIAGNOSTICS FRAMEWORK.

Single streaming pass over all permits. Runs all four signals (APN, Address, Geo,
Legal), and produces:

  output/permit_diagnostics_unmatched.csv   - one row per union-unmatched permit:
        failure reason (per method), category, recoverability score, suggested fix
  output/diagnostics_framework.xlsx with sheets:
        Coverage          - per-signal + union + incremental
        Precision         - per-signal precision vs APN gold + pairwise agreement
        Reasons           - per-method match/no-match reason counts
        AddressCategories - failure-category breakdown of address mismatches
        Recoverability    - distribution of recoverability buckets
        ROI               - improvement opportunities ranked by expected coverage gain

Offline, deterministic. Run from project root:
  python -m scripts.run_diagnostics_framework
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
from parcel_linkage import normalize_address, STREET_TYPES
from utils.signal_eval import read_parcels, iter_permits, s, OUTPUT

ADDR_T, LEGAL_T, GEO_T = 88, 85, 50.0
M_LAT = 110_540.0
DIRECTIONALS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW",
                "NORTH", "SOUTH", "EAST", "WEST"}
SUFFIXES = {v.upper() for v in STREET_TYPES.values()} | {"AVENUE", "BOULEVARD", "PASS", "POINT"}
HIGHWAY = {"IH", "INTERSTATE", "HWY", "HIGHWAY", "US", "FM", "RR", "SVRD",
           "SB", "NB", "EB", "WB", "EXPY", "FWY", "TOLL", "RM", "SH", "LOOP"}
RECOVERABLE_ADDR = {"SAINT", "SUFFIX_MISSING", "DIRECTIONAL_DROP"}
_ORD = re.compile(r"^\d+(ST|ND|RD|TH)$")

PARCEL_COLS = ["ParcelNumberAlternate", "ParcelNumberRaw", "PropertyAddressFull",
               "PropertyAddressZIP", "PropertyLatitude", "PropertyLongitude",
               "LegalSubdivision", "LegalBlock1", "LegalLotNumber1",
               "LegalSection", "LegalPhase", "LegalUnit"]
PERMIT_COLS = ["Permit Num", "TCAD ID", "Original Address 1", "Original Zip",
               "Latitude", "Longitude", "Property Legal Description"]


def _norm(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def _addr_category(pname, cname, ratio):
    ps, cs = set(pname.split()), set(cname.split())
    only_p, only_c = ps - cs, cs - ps
    diff = only_p | only_c
    if not diff:
        return "TOKEN_ORDER"
    if "1/2" in ps or "1/2" in cs:
        return "HALF_ADDRESS"
    if (ps | cs) & HIGHWAY:
        return "HIGHWAY"
    if diff <= DIRECTIONALS:
        return "DIRECTIONAL_CONFLICT" if (only_p & DIRECTIONALS) and (only_c & DIRECTIONALS) else "DIRECTIONAL_DROP"
    if diff <= SUFFIXES:
        return "SUFFIX_CONFLICT" if (only_p & SUFFIXES) and (only_c & SUFFIXES) else "SUFFIX_MISSING"
    if "ST" in diff or "SAINT" in diff or "MC" in diff:
        return "SAINT"
    if any(_ORD.match(t) for t in diff):
        return "NUMBERED_STREET_DIFF"
    if (only_p and all(len(t) == 1 for t in only_p)) or (only_c and all(len(t) == 1 for t in only_c)):
        return "LETTERED_DIFF"
    return "DIFFERENT_STREET" if ratio < 60 else "OTHER_NEARMISS"


def build_indexes():
    t = time.time()
    print("Indexing parcels (apn/account/address/legal/geo) ...")
    parcels = read_parcels(PARCEL_COLS)
    apn_set, acct_set, acct_int = set(), set(), set()
    by_block = defaultdict(list)        # (zip,num) -> [(name, apn)]
    by_subdiv = defaultdict(list)       # key -> [(apn, comp)]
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
    return dict(apn=apn_set, acct=acct_set, acct_int=acct_int, by_block=by_block,
                by_subdiv=by_subdiv, by_kl=by_kl, keys=list(by_subdiv.keys()),
                px=px, py=py, gapn=gapn, grid=grid, mlon=mlon)


def recoverability(apn_r, addr_cat, addr_r, geo_r, legal_r,
                   has_addr, has_coords, has_legal, has_key):
    """Return (bucket, score 0-100, suggested_fix) for a union-unmatched permit."""
    if addr_cat in RECOVERABLE_ADDR:
        return ("Matcher fix", 80, "Fix address normalization (Saint/suffix/directional)")
    absent = ("absent" in apn_r or "no parcel" in addr_r or "no parcel near" in geo_r
              or "not in parcels" in legal_r
              or addr_cat in ("DIFFERENT_STREET", "NUMBERED_STREET_DIFF", "LETTERED_DIFF"))
    if absent:
        return ("Data gap (parcel absent)", 35, "Acquire complete parcel file")
    if has_coords is False and has_addr:
        return ("Enrichment (geocode)", 50, "Geocode coordinates from address (TIGER)")
    if not (has_key or has_addr or has_coords or has_legal):
        return ("Manual / enrichment", 10, "Mine permit Description field; manual review")
    return ("Data quality", 20, "Clean keys/address; mine Description field")


def main():
    t0 = time.time()
    ix = build_indexes()
    apn_set, acct_set, acct_int = ix["apn"], ix["acct"], ix["acct_int"]
    by_block, by_subdiv, by_kl, keys = ix["by_block"], ix["by_subdiv"], ix["by_kl"], ix["keys"]
    px, py, gapn, grid, mlon = ix["px"], ix["py"], ix["gapn"], ix["grid"], ix["mlon"]

    addr_cache, legal_cache, geo_cache, rkey_cache = {}, {}, {}, {}

    def apn_match(raw):
        d = "" if (raw is None or isinstance(raw, float)) else re.sub(r"\D", "", str(raw))
        if not d:
            return None, "blank TCAD ID", False
        if len(d) >= 10:
            c = canonical_apn(d)
            return (c, "matched: geo APN", True) if c in apn_set else (None, "parcel absent (geo id)", True)
        if d in acct_set or int(d) in acct_int:
            return d, "matched: account", True
        return None, "parcel absent (account)", True

    def addr_match(zip5, num, name):
        if not num:
            return None, "blank/unparseable address", None, False
        if not zip5:
            return None, "blank ZIP", None, True
        ck = (zip5, num, name)
        if ck in addr_cache:
            return addr_cache[ck]
        cands = by_block.get((zip5, num))
        if not cands:
            res = (None, "no parcel at ZIP+number", None, True)
        else:
            best_r, best_c, best_a = 0, "", None
            for cn, ca in cands:
                r = fuzz.token_sort_ratio(name, cn)
                if r > best_r:
                    best_r, best_c, best_a = r, cn, ca
            if best_r >= ADDR_T:
                res = (best_a, "matched", None, True)
            else:
                res = (None, "street-name mismatch", _addr_category(name, best_c, best_r), True)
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
            return None, "blank legal", False
        if text in legal_cache:
            return legal_cache[text]
        comp = parse_legal(text)
        key = comp["subdivision_key"]
        if not key:
            res = (None, "unparseable legal", True)
        else:
            rk = resolve_key(key)
            if rk is None:
                res = (None, "subdivision not in parcels", True)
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
                res = (best_a, "matched", True) if best_s >= LEGAL_T else (None, "lot/block mismatch", True)
        legal_cache[text] = res
        return res

    def geo_match(raw_la, raw_lo):
        try:
            la, lo = float(s(raw_la)), float(s(raw_lo))
        except ValueError:
            return None, "blank coordinates", False, None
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
        if best_d == float("inf"):
            res = (None, "no parcel near coordinates", True, None)
        elif best_d <= GEO_T:
            res = (best_a, "matched", True, round(best_d, 1))
        else:
            res = (None, "nearest > 50 m", True, round(best_d, 1))
        geo_cache[ck] = res
        return res

    # accumulators
    n = 0
    cov = Counter()                                   # per-signal matched
    reasons = {m: Counter() for m in ("APN", "Address", "Geo", "Legal")}
    addr_cats = Counter()
    gold = {"Address": [0, 0], "Geo": [0, 0], "Legal": [0, 0]}   # [both,agree] vs APN
    union_matched = 0
    rec_buckets = Counter()
    roi = Counter()
    unmatched_rows = []

    out_csv = os.path.join(OUTPUT, "permit_diagnostics_unmatched.csv")
    os.makedirs(OUTPUT, exist_ok=True)
    fcsv = open(out_csv, "w", newline="", encoding="utf-8")
    writer = csv.writer(fcsv)
    writer.writerow(["permit_id", "apn_reason", "address_reason", "address_category",
                     "geo_reason", "legal_reason", "recoverability_bucket",
                     "recoverability_score", "suggested_fix"])

    t = time.time()
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        pid = s(rec.get("Permit Num"))
        a_apn, a_r, a_keyed = apn_match(rec.get("TCAD ID"))
        num, name = _norm(rec.get("Original Address 1"))
        ad_apn, ad_r, ad_cat, ad_has = addr_match(s(rec.get("Original Zip"))[:5], num, name)
        lg_apn, lg_r, lg_has = legal_match(s(rec.get("Property Legal Description")))
        ge_apn, ge_r, ge_has, ge_d = geo_match(rec.get("Latitude"), rec.get("Longitude"))

        if a_apn:
            cov["APN"] += 1
        if ad_apn:
            cov["Address"] += 1
        if ge_apn:
            cov["Geo"] += 1
        if lg_apn:
            cov["Legal"] += 1
        reasons["APN"][("matched" if a_apn else a_r)] += 1
        reasons["Address"][("matched" if ad_apn else ad_r)] += 1
        reasons["Geo"][("matched" if ge_apn else ge_r)] += 1
        reasons["Legal"][("matched" if lg_apn else lg_r)] += 1
        if ad_cat:
            addr_cats[ad_cat] += 1

        # precision vs APN gold
        if a_apn:
            for sigk, v in (("Address", ad_apn), ("Geo", ge_apn), ("Legal", lg_apn)):
                if v is not None:
                    gold[sigk][0] += 1
                    if v == a_apn:
                        gold[sigk][1] += 1

        matched_any = bool(a_apn or ad_apn or ge_apn or lg_apn)
        if matched_any:
            union_matched += 1
        else:
            bucket, score, fix = recoverability(
                a_r, ad_cat, ad_r, ge_r, lg_r,
                has_addr=bool(num), has_coords=ge_has, has_legal=lg_has,
                has_key=a_keyed)
            rec_buckets[bucket] += 1
            roi[bucket] += 1
            writer.writerow([pid, a_r, ad_r, ad_cat or "", ge_r, lg_r, bucket, score, fix])
            if len(unmatched_rows) < 200_000:
                unmatched_rows.append({"permit_id": pid, "apn_reason": a_r,
                    "address_reason": ad_r, "address_category": ad_cat or "",
                    "geo_reason": ge_r, "legal_reason": lg_r,
                    "recoverability_bucket": bucket, "recoverability_score": score,
                    "suggested_fix": fix})
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")
    fcsv.close()

    pct = lambda x: round(100 * x / n, 2)
    none = n - union_matched

    # ---- dashboards ----
    coverage = pd.DataFrame([
        {"signal": k, "matched": cov[k], "coverage_pct": pct(cov[k])}
        for k in ("APN", "Address", "Geo", "Legal")] + [
        {"signal": "UNION(any)", "matched": union_matched, "coverage_pct": pct(union_matched)},
        {"signal": "NONE", "matched": none, "coverage_pct": pct(none)}])

    precision = pd.DataFrame([
        {"signal": k, "compared_vs_APN": gold[k][0], "same_parcel": gold[k][1],
         "precision_pct": (round(100 * gold[k][1] / gold[k][0], 2) if gold[k][0] else 0)}
        for k in ("Address", "Geo", "Legal")])

    reason_rows = []
    for m in ("APN", "Address", "Geo", "Legal"):
        for r, c in reasons[m].most_common():
            reason_rows.append({"signal": m, "reason": r, "count": c, "pct_all": pct(c)})
    reasons_df = pd.DataFrame(reason_rows)

    addrcat_df = pd.DataFrame([{"category": k, "count": c, "pct_of_mismatch": round(100*c/sum(addr_cats.values()), 2)}
                               for k, c in addr_cats.most_common()])

    rec_df = pd.DataFrame([{"recoverability_bucket": k, "permits": c, "pct_all": pct(c)}
                           for k, c in rec_buckets.most_common()])

    # ROI: expected union-coverage gain per lever (among the unmatched set)
    roi_meta = {
        "Matcher fix": ("Address normalization (Saint/suffix/dir)", "Low", "High"),
        "Data gap (parcel absent)": ("Acquire complete parcel file", "Procurement", "~100%"),
        "Enrichment (geocode)": ("Geocode blank coords (TIGER)", "Medium", "Med"),
        "Manual / enrichment": ("Mine Description field / manual", "High", "Low"),
        "Data quality": ("Clean keys & address", "Medium", "Med"),
    }
    roi_df = pd.DataFrame([
        {"opportunity": roi_meta.get(k, (k, "", ""))[0], "lever": k,
         "recoverable_permits": c, "expected_union_gain_pct": pct(c),
         "effort": roi_meta.get(k, ("", "?", ""))[1],
         "precision_outlook": roi_meta.get(k, ("", "", "?"))[2]}
        for k, c in roi.most_common()]).sort_values("recoverable_permits", ascending=False)

    out_xlsx = os.path.join(OUTPUT, "diagnostics_framework.xlsx")
    with pd.ExcelWriter(out_xlsx) as xw:
        coverage.to_excel(xw, sheet_name="Coverage", index=False)
        precision.to_excel(xw, sheet_name="Precision", index=False)
        reasons_df.to_excel(xw, sheet_name="Reasons", index=False)
        addrcat_df.to_excel(xw, sheet_name="AddressCategories", index=False)
        rec_df.to_excel(xw, sheet_name="Recoverability", index=False)
        roi_df.to_excel(xw, sheet_name="ROI", index=False)
        pd.DataFrame(unmatched_rows).to_excel(xw, sheet_name="Unmatched_sample", index=False)

    print("\n==== COVERAGE ===="); print(coverage.to_string(index=False))
    print("\n==== PRECISION (vs APN) ===="); print(precision.to_string(index=False))
    print("\n==== ROI (ranked by expected union gain) ===="); print(roi_df.to_string(index=False))
    print(f"\nUnmatched permits: {none:,} ({pct(none)}%)")
    print(f"Wrote {out_csv}")
    print(f"Wrote {out_xlsx}  (runtime {time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
