"""
Gold dataset loader: a curated permit_id -> parcel_id truth set.

The natural gold set for this project is the APN-exact matches (highest
confidence): build one with `build_gold_from_apn(...)` and treat it as truth to
measure the precision of the fuzzy signals (address/legal/owner). Or supply a
hand-curated CSV with columns: permit_id,parcel_id.
"""
import csv
import os
from typing import Dict


def load_gold(path: str) -> Dict[str, str]:
    gold: Dict[str, str] = {}
    if not path or not os.path.exists(path):
        return gold
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            pid = (row.get("permit_id") or "").strip()
            par = (row.get("parcel_id") or "").strip()
            if pid and par:
                gold[pid] = par
    return gold


def build_gold_from_apn(result, path: str) -> Dict[str, str]:
    """Persist the APN_EXACT links from a LinkageResult as a gold set."""
    gold = {m.permit_id: m.parcel_id for m in result.matched
            if m.match_method == "APN_EXACT"}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["permit_id", "parcel_id"])
        for pid, par in gold.items():
            w.writerow([pid, par])
    return gold
