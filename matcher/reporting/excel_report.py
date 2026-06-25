"""Excel report from a LinkageResult: Summary | Matched | Unmatched | By Method."""
import os

import pandas as pd

from matcher.models import LinkageResult


def _save(path, sheets):
    """Write {name: df}; fall back to *_new.xlsx if the target is locked."""
    for attempt in (path, os.path.splitext(path)[0] + "_new.xlsx"):
        try:
            os.makedirs(os.path.dirname(attempt) or ".", exist_ok=True)
            with pd.ExcelWriter(attempt, engine="openpyxl") as xw:
                for name, d in sheets.items():
                    d.to_excel(xw, sheet_name=name, index=False)
            if attempt != path:
                print(f"  (original locked -> wrote {attempt})")
            return attempt
        except PermissionError:
            continue
    return path


def summarize(result: LinkageResult) -> pd.DataFrame:
    total = result.total
    pct = lambda x: round(100 * x / total, 2) if total else 0
    rows = [{"metric": "total_permits", "value": total},
            {"metric": "linked", "value": len(result.matched)},
            {"metric": "linked_pct", "value": pct(len(result.matched))},
            {"metric": "unmatched", "value": len(result.unmatched)},
            {"metric": "unmatched_pct", "value": pct(len(result.unmatched))}]
    for method, n in sorted(result.by_method().items(), key=lambda kv: -kv[1]):
        rows.append({"metric": f"  {method}", "value": n})
    return pd.DataFrame(rows)


def write_report(result: LinkageResult, path: str) -> str:
    matched = pd.DataFrame([m.as_dict() for m in result.matched])
    unmatched = pd.DataFrame([
        {"permit_id": p.permit_id, "address": p.address, "owner": p.owner,
         "apn": p.apn, "legal_description": p.legal_description,
         "zip": p.zip, "city": p.city, "county": p.county}
        for p in result.unmatched])
    by_method = (matched.groupby("match_method")
                 .agg(count=("permit_id", "size"),
                      avg_score=("score", "mean"),
                      confidence=("confidence", "first")).reset_index()
                 if not matched.empty else pd.DataFrame())
    target = _save(path, {"Summary": summarize(result), "Matched": matched,
                          "Unmatched": unmatched, "By Method": by_method})
    print(f"Wrote {target}")
    return target
