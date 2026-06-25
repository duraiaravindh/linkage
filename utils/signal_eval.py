"""
Shared helpers for the standalone single-signal evaluation scripts
(scripts/run_apn_match.py, run_address_match.py, run_legal_match.py).

No orchestrator, no confidence aggregation — each script measures ONE signal's
raw matching power against parcel.csv and writes a 3-sheet Excel report. This
module only handles the plumbing they share: loading parcels, streaming permits,
writing the report, and rebuilding output/signal_comparison.xlsx.
"""

from __future__ import annotations

import os
import json
import glob

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT = os.path.join(ROOT, "output")
_SIDECAR = os.path.join(OUTPUT, "_signal_eval")

# Excel caps a sheet at 1,048,576 rows; keep detail sheets well under that.
MAX_DETAIL_ROWS = 100_000


def _resolve(name):
    for cand in (os.path.join(ROOT, "input", name), os.path.join(ROOT, name)):
        if os.path.exists(cand):
            return cand
    return os.path.join(ROOT, "input", name)


PARCEL_CSV = _resolve("parcel.csv")


def _resolve_permits():
    """Resolve permits file - prefer CSV over Excel for faster loading."""
    csv_path = _resolve("tabs.csv")
    if os.path.exists(csv_path):
        return csv_path
    return _resolve("tabs.xlsx")


PERMITS_CSV = _resolve_permits()


def s(v) -> str:
    """Coerce a pandas cell to a clean string ('' for NaN / None)."""
    if v is None or isinstance(v, float):   # NaN is a float in pandas
        return ""
    return str(v).strip()


def read_parcels(usecols):
    """Load the parcel file (small enough to hold in memory)."""
    return pd.read_csv(PARCEL_CSV, usecols=usecols, dtype=str)


def _extract_owner_from_extended_data(extended_data):
    """Extract owner_name from extended_data JSON string if present."""
    if not extended_data:
        return ""
    try:
        data = json.loads(extended_data)
        return s(data.get("owner_name", ""))
    except (json.JSONDecodeError, TypeError):
        return ""


def iter_permits(usecols, chunksize=400_000):
    """Yield permit rows as dicts from CSV or Excel, extracting owner_name from extended_data."""
    if PERMITS_CSV.lower().endswith('.csv'):
        import csv
        with open(PERMITS_CSV, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for rec in reader:
                # Extract owner_name from extended_data JSON if present
                if "extended_data" in rec:
                    rec["owner_name"] = _extract_owner_from_extended_data(rec.get("extended_data", ""))
                yield rec
    else:
        df = pd.read_excel(PERMITS_CSV, dtype=str)
        # Add owner_name column by extracting from extended_data JSON
        if "extended_data" in df.columns:
            df["owner_name"] = df["extended_data"].apply(_extract_owner_from_extended_data)
        for rec in df.to_dict("records"):
            yield rec


def write_signal_report(signal, out_path, matched, unmatched, summary,
                        max_detail=MAX_DETAIL_ROWS):
    """Write a 3-sheet workbook: Matched Records, Unmatched Records, Summary.

    `matched`/`unmatched` are lists of dicts (already capped at max_detail by the
    caller); `summary` is a metric->value dict with the TRUE full totals.
    """
    os.makedirs(OUTPUT, exist_ok=True)
    summary_rows = [{"metric": k, "value": v} for k, v in summary.items()]
    summary_rows.append({"metric": "detail_rows_capped_at", "value": max_detail})

    with pd.ExcelWriter(out_path) as xw:
        pd.DataFrame(matched).to_excel(xw, sheet_name="Matched Records", index=False)
        pd.DataFrame(unmatched).to_excel(xw, sheet_name="Unmatched Records", index=False)
        pd.DataFrame(summary_rows).to_excel(xw, sheet_name="Summary", index=False)
    print(f"Wrote {out_path}")

    _record_for_comparison(signal, summary)


def _record_for_comparison(signal, summary):
    """Persist a small sidecar and rebuild output/signal_comparison.xlsx so the
    comparison stays current after each script runs."""
    os.makedirs(_SIDECAR, exist_ok=True)
    with open(os.path.join(_SIDECAR, f"{signal}.json"), "w", encoding="utf-8") as fh:
        json.dump({"signal": signal,
                   "matched": summary["matched_records"],
                   "coverage_pct": summary["coverage_pct"],
                   "avg_score": summary["average_score"]}, fh)

    rows = []
    for path in sorted(glob.glob(os.path.join(_SIDECAR, "*.json"))):
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        rows.append({"Signal": d["signal"], "Matched Count": d["matched"],
                     "Coverage %": d["coverage_pct"], "Average Score": d["avg_score"]})
    comp_path = os.path.join(OUTPUT, "signal_comparison.xlsx")
    pd.DataFrame(rows).to_excel(comp_path, index=False)
    print(f"Updated {comp_path}")


class Collector:
    """Accumulates matched/unmatched rows (capped) + running totals."""

    def __init__(self, max_detail=MAX_DETAIL_ROWS):
        self.max_detail = max_detail
        self.matched, self.unmatched = [], []
        self.total = self.n_matched = self.n_unmatched = 0
        self.score_sum = 0.0

    def add_match(self, row, score):
        self.total += 1
        self.n_matched += 1
        self.score_sum += score
        if len(self.matched) < self.max_detail:
            self.matched.append(row)

    def add_unmatch(self, row):
        self.total += 1
        self.n_unmatched += 1
        if len(self.unmatched) < self.max_detail:
            self.unmatched.append(row)

    def summary(self, runtime_s):
        return {
            "total_records": self.total,
            "matched_records": self.n_matched,
            "unmatched_records": self.n_unmatched,
            "coverage_pct": round(100 * self.n_matched / self.total, 2) if self.total else 0,
            "runtime_seconds": round(runtime_s, 1),
            "average_score": round(self.score_sum / self.n_matched, 2) if self.n_matched else 0,
        }
