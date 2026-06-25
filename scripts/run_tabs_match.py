"""
TABS (statewide permits) -> Travis County parcel matching, filtered to
Travis county OR Austin city.

Self-contained: address cascade (ZIP+NUM -> NUM+NAME -> NUM_ONLY) + a SAFE owner
rescue (token_sort only, requires a real 2-token name on both sides + >=2 shared
tokens -> no token_set subset inflation). Includes highway normalization
(I-35/IH -> INTERSTATE, RR/RM -> RANCH ROAD, FM, SH/HWY -> STATE HIGHWAY).

Owner name is parsed from the TABS `extended_data` JSON.

Output: output/tabs_travis_austin_matches.xlsx
  Sheets: Matched | Owner Rescued | Unmatched | Summary

Run from project root:
  python -m scripts.run_tabs_match
"""

import os
import sys
import json
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
from rapidfuzz import fuzz

from utils.signal_eval import read_parcels, s, OUTPUT
# Canonical normalization lives in utils.address (single source of truth).
from utils.address import clean_owner, safe_owner_score, norm_address as _norm

NAME_THRESHOLD = 88
NUM_ONLY_THRESHOLD = 95
OWNER_THRESHOLD = 90            # hardened (was 88 with token_set inflation)

TABS_CSV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "input", "tabs.csv")
PARCEL_COLS = ["ParcelNumberAlternate", "PropertyAddressFull", "PropertyAddressZIP",
               "PropertyAddressCity", "PartyOwner1NameFull",
               "PropertyLatitude", "PropertyLongitude"]
TABS_COLS = ["permit_number", "address", "city", "county", "state", "zip",
             "latitude", "longitude", "extended_data"]


def save_xlsx(path, sheets):
    """Write sheets dict {name: df}; if the file is open/locked, fall back to *_new."""
    target = path
    for attempt in (path, os.path.splitext(path)[0] + "_new.xlsx"):
        try:
            with pd.ExcelWriter(attempt, engine="openpyxl") as xw:
                for name, d in sheets.items():
                    d.to_excel(xw, sheet_name=name, index=False)
            if attempt != path:
                print(f"  (original locked -> wrote {attempt})")
            return attempt
        except PermissionError:
            target = attempt
    return target


def unmatch_reason(p_num, p_name, addr_score, owner_raw, owner_score):
    """Explain WHY a record failed both stages."""
    if not p_name and not p_num:
        return "blank / unparseable address"
    if not p_num:
        return "missing street number (cannot block)"
    if addr_score == 0:
        base = "no parcel at this number (parcel absent from file)"
    elif addr_score >= 80:
        base = f"address near-miss {addr_score} (likely different street / true parcel absent)"
    else:
        base = f"address low score {addr_score} (different street)"
    if not str(owner_raw).strip():
        return base + "; no owner to rescue"
    if owner_score and owner_score < OWNER_THRESHOLD:
        return base + f"; owner near-miss {owner_score} (< {OWNER_THRESHOLD})"
    return base + "; owner not found / single-name"


def best_addr(p_name, candidates):
    bs, ba, bapn, bown, blat, blon = 0, "", "", "", "", ""
    for nm, full, apn, own, lat, lon in candidates:
        sc = max(fuzz.token_sort_ratio(p_name, nm), fuzz.token_set_ratio(p_name, nm))
        if sc > bs:
            bs, ba, bapn, bown, blat, blon = sc, full, apn, own, lat, lon
    return bs, ba, bapn, bown, blat, blon


def get_owner(ext):
    try:
        return s(json.loads(ext).get("owner_name"))
    except Exception:
        return ""


def build_index(parcels):
    by_block, by_num_name, by_num, by_owner = (defaultdict(list) for _ in range(4))
    for rec in parcels.to_dict("records"):
        num, name, full = _norm(rec.get("PropertyAddressFull"))
        if not num:
            continue
        apn = s(rec.get("ParcelNumberAlternate"))
        own = s(rec.get("PartyOwner1NameFull"))
        lat, lon = s(rec.get("PropertyLatitude")), s(rec.get("PropertyLongitude"))
        zip5 = s(rec.get("PropertyAddressZIP"))[:5]
        entry = (name, full, apn, own, lat, lon)
        by_block[(zip5, num)].append(entry)
        by_num_name[(num, name)].append(entry)
        by_num[num].append(entry)
        oc = clean_owner(own)
        if len(oc.split()) >= 2:
            by_owner[oc.split()[0]].append((oc, own, full, apn, lat, lon))
    return by_block, by_num_name, by_num, by_owner


def main():
    t0 = time.time()
    print("Indexing parcels ...")
    parcels = read_parcels(PARCEL_COLS)
    by_block, by_num_name, by_num, by_owner = build_index(parcels)
    print(f"  {len(by_block):,} ZIP+NUM blocks ({time.time()-t0:.0f}s)")

    print("Loading TABS ...")
    tabs = pd.read_csv(TABS_CSV, dtype=str, usecols=lambda c: c in TABS_COLS)
    county = tabs["county"].fillna("").str.upper().str.strip()
    city = tabs["city"].fillna("").str.upper().str.strip()
    is_travis = (county == "TRAVIS")
    is_austin = (city == "AUSTIN")
    n_travis = int(is_travis.sum())
    n_austin = int(is_austin.sum())
    n_overlap = int((is_travis & is_austin).sum())
    mask = is_travis | is_austin
    tabs = tabs[mask].copy()
    tabs["_is_travis"] = is_travis[mask].values
    tabs["_is_austin"] = is_austin[mask].values
    print(f"  Travis county = {n_travis:,}")
    print(f"  Austin city   = {n_austin:,}")
    print(f"  Overlap (both)= {n_overlap:,}")
    print(f"  Union (total) = {len(tabs):,}")

    all_rows = []
    for rec in tabs.to_dict("records"):
        pid = s(rec.get("permit_number"))
        addr_raw = s(rec.get("address"))
        zip5 = s(rec.get("zip"))[:5]
        owner = get_owner(rec.get("extended_data"))
        p_num, p_name, p_full = _norm(addr_raw)

        # ---- address cascade (skip if no parseable street name -> avoids
        # empty-name false matches) ----
        bs, ba, bapn, bown, blat, blon, method = 0, "", "", "", "", "", ""
        if p_num and p_name:
            for key, idx, mname in (((zip5, p_num), by_block, "ZIP+NUM"),
                                    ((p_num, p_name), by_num_name, "NUM+NAME"),
                                    (p_num, by_num, "NUM_ONLY")):
                if bs >= NAME_THRESHOLD:
                    break
                sc, a, apn, own, lat, lon = best_addr(p_name, idx.get(key, []))
                if sc > bs:
                    bs, ba, bapn, bown, blat, blon, method = sc, a, apn, own, lat, lon, mname
        thr = NUM_ONLY_THRESHOLD if method == "NUM_ONLY" else NAME_THRESHOLD
        addr_matched = bool(p_num) and bool(p_name) and bs >= thr

        row = {"permit_number": pid,
               "in_travis_county": bool(rec.get("_is_travis")),
               "in_austin_city": bool(rec.get("_is_austin")),
               "tabs_address": p_full, "tabs_city": s(rec.get("city")),
               "tabs_county": s(rec.get("county")), "tabs_owner": owner,
               "parcel_address": ba, "parcel_apn": bapn, "parcel_owner": bown,
               "address_score": round(bs), "match_method": method,
               "owner_score": 0, "match_tier": ""}

        os_score = 0
        if addr_matched:
            row["match_tier"] = "address_matched"
            row["match_reason"] = f"address matched via {method} (score {row['address_score']})"
        else:
            # ---- safe owner rescue ----
            oc = clean_owner(owner)
            op_apn, op_addr, op_owner = "", "", ""
            if len(oc.split()) >= 2:
                for cclean, craw, cfull, capn, clat, clon in by_owner.get(oc.split()[0], []):
                    sc = safe_owner_score(oc, cclean)
                    if sc > os_score:
                        os_score, op_apn, op_addr, op_owner = sc, capn, cfull, craw
            row["owner_score"] = os_score
            if os_score >= OWNER_THRESHOLD:
                row["parcel_apn"] = op_apn or row["parcel_apn"]
                row["parcel_address"] = op_addr or row["parcel_address"]
                row["parcel_owner"] = op_owner or row["parcel_owner"]
                row["match_tier"] = "owner_rescued"
                row["match_reason"] = f"owner-name matched (score {os_score})"
            else:
                row["match_tier"] = "unmatched"
                row["match_reason"] = unmatch_reason(p_num, p_name, round(bs), owner, os_score)
        all_rows.append(row)

    df = pd.DataFrame(all_rows)

    def scope_summary(label, sub):
        n = len(sub)
        m = int((sub["match_tier"] == "address_matched").sum())
        r = int((sub["match_tier"] == "owner_rescued").sum())
        u = int((sub["match_tier"] == "unmatched").sum())
        p = lambda x: round(100 * x / n, 2) if n else 0
        return {"scope": label, "records": n, "address_matched": m,
                "address_%": p(m), "owner_rescued": r, "owner_%": p(r),
                "linked": m + r, "linked_%": p(m + r), "unmatched": u}

    travis_df = df[df["in_travis_county"]]
    austin_df = df[df["in_austin_city"]]
    overlap_df = df[df["in_travis_county"] & df["in_austin_city"]]
    summary = pd.DataFrame([
        scope_summary("Travis County", travis_df),
        scope_summary("Austin City", austin_df),
        scope_summary("Overlap (both)", overlap_df),
        scope_summary("Union (total)", df),
    ])

    out = save_xlsx(os.path.join(OUTPUT, "tabs_travis_austin_matches.xlsx"), {
        "Summary": summary, "Travis County": travis_df,
        "Austin City": austin_df, "Overlap (both)": overlap_df})

    # ---- separate COMBINED workbook (Travis + Austin union) with reasons ----
    matched_all = df[df["match_tier"] != "unmatched"].copy()
    unmatched_all = df[df["match_tier"] == "unmatched"].copy()
    reasons = df["match_reason"].value_counts().reset_index()
    reasons.columns = ["reason", "count"]
    reasons["pct"] = (100 * reasons["count"] / len(df)).round(2)
    combo = save_xlsx(os.path.join(OUTPUT, "tabs_combined_reason.xlsx"), {
        "Reason Summary": reasons, "Matched": matched_all, "Unmatched": unmatched_all})

    print("\n==== TABS Travis County vs Austin City ====")
    print(summary.to_string(index=False))
    print(f"\nWrote {out}")
    print(f"Wrote {combo}  (combined union: {len(matched_all):,} matched, {len(unmatched_all):,} unmatched)")
    print("\nTop reasons:")
    print(reasons.head(12).to_string(index=False))
    print(f"\nWrote {out}  ({time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
