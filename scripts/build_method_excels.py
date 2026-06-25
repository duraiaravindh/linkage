"""
Build native per-method Excel workbooks from the full CSV lists.

Excel caps a sheet at 1,048,576 rows, so each method's matched list (1.5-2M) is
split across Matched_1, Matched_2, ... sheets; the unmatched list (< 1M) fits in
one Unmatched sheet. Reads the CSVs produced by run_method_lists (no re-stream).

Output (output/method_lists/):
  apn_full.xlsx  address_full.xlsx  geo_full.xlsx  legal_full.xlsx
    sheets: Summary, Matched_1[, Matched_2...], Unmatched

Run from project root:
  python -m scripts.build_method_excels
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd

from utils.signal_eval import OUTPUT

LISTS_DIR = os.path.join(OUTPUT, "method_lists")
CHUNK = 1_000_000          # rows per Matched sheet (< Excel's 1,048,576 limit)
METHODS = ["apn", "address", "geo", "legal"]


def main():
    for m in METHODS:
        t = time.time()
        csv_path = os.path.join(LISTS_DIR, f"{m}_list.csv")
        if not os.path.exists(csv_path):
            print(f"  skip {m}: {csv_path} not found")
            continue
        # dtype=str keeps leading zeros on permit_id / parcel_apn
        df = pd.read_csv(csv_path, dtype=str).fillna("")
        matched = df[df["matched"] == "1"].drop(columns=["matched"])
        unmatched = df[df["matched"] == "0"].drop(columns=["matched"])

        out = os.path.join(LISTS_DIR, f"{m}_full.xlsx")
        with pd.ExcelWriter(out, engine="openpyxl") as xw:
            pd.DataFrame([
                {"metric": "method", "value": m.upper()},
                {"metric": "total_permits", "value": len(df)},
                {"metric": "matched", "value": len(matched)},
                {"metric": "unmatched", "value": len(unmatched)},
                {"metric": "coverage_pct", "value": round(100*len(matched)/len(df), 2)},
            ]).to_excel(xw, sheet_name="Summary", index=False)

            # matched -> chunked sheets
            n_chunks = (len(matched) + CHUNK - 1) // CHUNK
            for i in range(max(1, n_chunks)):
                part = matched.iloc[i*CHUNK:(i+1)*CHUNK]
                part.to_excel(xw, sheet_name=f"Matched_{i+1}", index=False)

            unmatched.to_excel(xw, sheet_name="Unmatched", index=False)

        print(f"  {m}: matched={len(matched):,} ({n_chunks} sheet(s)), "
              f"unmatched={len(unmatched):,} -> {out}  ({time.time()-t:.0f}s)")


if __name__ == "__main__":
    main()
