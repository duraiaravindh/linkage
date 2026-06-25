"""
Rebuild per-method workbooks keyed on APN pairs (permit_apn, parcel_apn).

One parcel has ~3.8 permits, so the per-permit lists overflow Excel. Collapsing to
unique (permit_apn, parcel_apn) pairs (+ permit_count) shrinks each matched list to
the number of distinct parcels (~hundreds of k), which fits a single Excel sheet.

permit_apn = canonical of the permit's TCAD ID (10-digit geo base, or 6-digit
account). Joined positionally onto the full method lists (same stream order), so
no re-matching is needed.

Output (output/sample_output/, falling back to output/method_lists/):
  apn_matches.xlsx, address_matches.xlsx, geo_matches.xlsx, legal_matches.xlsx
    Summary | Matched (permit_apn, parcel_apn, permit_count) | Unmatched (...)

Run from project root:
  python -m scripts.build_apn_pairs
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from utils.signal_eval import OUTPUT, PERMITS_CSV

LISTS_DIR = os.path.join(OUTPUT, "method_lists")
PRIMARY_OUT = os.path.join(OUTPUT, "sample_output")
METHODS = ["apn", "address", "geo", "legal"]


def permit_apn_series():
    """Canonical permit_apn (from TCAD ID) in permits.csv stream order."""
    tcad = pd.read_csv(PERMITS_CSV, usecols=["TCAD ID"], dtype=str)["TCAD ID"]
    digits = tcad.fillna("").astype(str).str.replace(r"\D", "", regex=True)
    return pd.Series(np.where(digits.str.len() >= 10, digits.str[:10], digits))


def write_book(path, method, matched_pairs, unmatched_pairs, n_total):
    n_m = int(matched_pairs["permit_count"].sum())
    summary = pd.DataFrame([
        {"metric": "method", "value": method.upper()},
        {"metric": "total_permits", "value": n_total},
        {"metric": "matched_permits", "value": n_m},
        {"metric": "unmatched_permits", "value": n_total - n_m},
        {"metric": "coverage_pct", "value": round(100 * n_m / n_total, 2)},
        {"metric": "matched_unique_pairs", "value": len(matched_pairs)},
        {"metric": "unmatched_unique_rows", "value": len(unmatched_pairs)},
    ])
    with pd.ExcelWriter(path, engine="openpyxl") as xw:
        summary.to_excel(xw, sheet_name="Summary", index=False)
        matched_pairs.to_excel(xw, sheet_name="Matched", index=False)
        unmatched_pairs.to_excel(xw, sheet_name="Unmatched", index=False)


def main():
    t0 = time.time()
    print("Loading permit_apn (TCAD ID) ...")
    papn = permit_apn_series()
    print(f"  {len(papn):,} permits ({time.time()-t0:.0f}s)")

    os.makedirs(PRIMARY_OUT, exist_ok=True)
    for m in METHODS:
        t = time.time()
        df = pd.read_csv(os.path.join(LISTS_DIR, f"{m}_list.csv"), dtype=str).fillna("")
        if len(df) != len(papn):
            raise SystemExit(f"row mismatch for {m}: {len(df)} vs {len(papn)}")
        df["permit_apn"] = papn.values

        matched = df[df["matched"] == "1"]
        mp = (matched.groupby(["permit_apn", "parcel_apn"]).size()
              .reset_index(name="permit_count")
              .sort_values("permit_count", ascending=False))

        unm = df[df["matched"] == "0"]
        up = (unm.groupby(["permit_apn", "reason"]).size()
              .reset_index(name="permit_count")
              .sort_values("permit_count", ascending=False))
        up.insert(1, "parcel_apn", "")          # keep both apn cols common

        out = os.path.join(PRIMARY_OUT, f"{m}_matches.xlsx")
        try:
            write_book(out, m, mp, up, len(df))
        except PermissionError:                 # file open in Excel -> fallback
            out = os.path.join(LISTS_DIR, f"{m}_pairs.xlsx")
            write_book(out, m, mp, up, len(df))
        print(f"  {m}: matched_pairs={len(mp):,}, unmatched_rows={len(up):,} "
              f"-> {out}  ({time.time()-t:.0f}s)")

    print(f"\nDone ({time.time()-t0:.0f}s)")


if __name__ == "__main__":
    main()
