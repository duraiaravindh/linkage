"""
Data Quality Checker — TABS permit data quality assessment.

Inspects tabs.xlsx data for address quality issues that impact matching
against parcel data. Focuses on address/zip quality since tabs data
lacks TCAD IDs and legal descriptions.

Usage:
    python quality_checker_tabs.py --input tabs.xlsx --parcels inputs/parcel.csv \
        --output-dir ./quality_output [--strict]

Outputs (in --output-dir):
  quality_report.txt | quality_report.json
  manual_review.csv
"""
from __future__ import annotations

import os
import re
import sys
import json
import csv
import argparse
from collections import Counter, defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pandas as pd
from rapidfuzz import fuzz, process

CHUNK = 400_000
MANUAL_CAP = 2000            # max manual-review rows exported per issue
EX = 5                       # examples kept per check

# ---- check metadata: code -> (category, severity, description) ----
META = {
    "C1": ("Address", "HIGH", "Blank/00000 Zip (blocking key)"),
    "C2": ("Address", "MEDIUM", "Malformed ZIP (not 5 digits)"),
    "C3": ("Address", "HIGH", "Blank Address"),
    "C4": ("Address", "MEDIUM", "Missing street number"),
    "C5": ("Address", "LOW", "Unit/suite clutter in address"),
    "C6": ("Address", "LOW", "Address range in street number"),
    "C7": ("Address", "LOW", "Un-expanded abbreviations in address"),
    "G1": ("Address", "MEDIUM", "Permit ZIPs absent from parcels"),
    "G2": ("Address", "INFO", "Distinct counties in dataset"),
    "G3": ("Address", "INFO", "Distinct cities in dataset"),
}

_RE_UNIT = re.compile(r"\b(SUITE|STE|APT|UNIT|BLDG|FL|FLOOR)\b|#")
_RE_RANGE = re.compile(r"^\s*\d+\s*-\s*\d+")
_ABBR = ["RD", "ST", "DR", "AVE", "BLVD", "LN", "CT", "CV", "TRL", "PKWY", "HWY"]
_RE_ABBR = {a: re.compile(rf"\b{a}\b", re.I) for a in _ABBR}


def _digits(v):
    return re.sub(r"\D", "", "" if v is None or (isinstance(v, float)) else str(v))


def _blank(s):
    return s is None or (isinstance(s, float)) or str(s).strip() == ""


class Report:
    def __init__(self):
        self.counts = Counter()
        self.examples = defaultdict(list)
        self.extra = defaultdict(dict)
        self.manual = []
        self._manual_per = Counter()
        self.autofix = Counter()

    def hit(self, code, n=1):
        self.counts[code] += n

    def example(self, code, val):
        if len(self.examples[code]) < EX and val not in self.examples[code]:
            self.examples[code].append(val)

    def review(self, code, rid, dataset, field, value, action):
        if self._manual_per[code] < MANUAL_CAP:
            self._manual_per[code] += 1
            self.manual.append({"record_id": rid, "dataset": dataset,
                                "issue_code": code, "issue_description": META[code][2],
                                "field_name": field, "field_value": value,
                                "suggested_action": action})


def _read_iter(path, cols):
    """Iterate over xlsx/csv in chunks."""
    if path.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(path, dtype=str)
        df = df[[c for c in cols if c in df.columns]]
        for i in range(0, len(df), CHUNK):
            yield df.iloc[i:i + CHUNK]
    else:
        for chunk in pd.read_csv(path, dtype=str, usecols=lambda c: c in cols, chunksize=CHUNK):
            yield chunk


def check_tabs(permits_path, rep, out_dir, parcel_zips=None):
    """Run QC checks on tabs.xlsx data."""
    cols = ["permit_number", "address", "zip", "city", "county", "state", "description"]
    fixed_path = os.path.join(out_dir, "auto_fixed_tabs.csv")
    fx = open(fixed_path, "w", newline="", encoding="utf-8")
    fw = csv.writer(fx)
    fw.writerow(["permit_id", "address_original", "address_clean", "unit_extracted",
                 "zip_original", "zip_fixed", "city", "county", "state"])

    permit_zips = set()
    abbr_counts = Counter()
    n = 0
    counties = Counter()
    cities = Counter()

    for chunk in _read_iter(permits_path, cols):
        for rec in chunk.to_dict("records"):
            n += 1
            pid = str(rec.get("permit_number", "")).strip()
            addr = str(rec.get("address", "")).strip()
            zp = rec.get("zip")
            city = str(rec.get("city", "")).strip()
            county = str(rec.get("county", "")).strip().lower()
            state = str(rec.get("state", "")).strip()
            desc = str(rec.get("description", "")).strip()

            if county:
                counties[county] += 1
            if city:
                cities[city] += 1

            # ---- C checks ----
            zd = _digits(zp)
            zip_fixed = zd[:5] if len(zd) >= 5 else zd
            if len(zd) == 9:
                rep.autofix["C2"] += 1

            addr_clean = _RE_UNIT.sub(" ", addr.upper()).strip()
            unit_m = _RE_UNIT.search(addr.upper())
            unit_extracted = unit_m.group(0) if unit_m else ""
            if unit_extracted:
                rep.autofix["C5"] += 1

            fw.writerow([pid, addr, addr_clean, unit_extracted,
                        "" if _blank(zp) else str(zp).strip(), zip_fixed,
                        city, county, state])

            if _blank(zp) or zd == "" or zd == "00000" or len(zd) < 5:
                rep.hit("C1")
                rep.review("C1", pid, "tabs", "zip", "" if _blank(zp) else str(zp),
                          "Missing/invalid ZIP")
            elif len(zd) not in (5, 9):
                rep.hit("C2")
                rep.example("C2", str(zp))

            if _blank(rec.get("address")):
                rep.hit("C3")
                rep.review("C3", pid, "tabs", "address", "", "Missing address")
            elif not re.match(r"^\s*\d", addr):
                rep.hit("C4")
                rep.example("C4", addr)

            if unit_extracted:
                rep.hit("C5")
                rep.example("C5", addr)
            if _RE_RANGE.match(addr):
                rep.hit("C6")
                rep.example("C6", addr)

            up = addr.upper()
            for a, rx in _RE_ABBR.items():
                if rx.search(up):
                    abbr_counts[a] += 1
                    rep.hit("C7")

            permit_zips.add(zd[:5] if len(zd) >= 5 else "")

        print(f"  tabs scanned: {n:,}")
    fx.close()

    # ---- G2 ----
    permit_zips.discard("")
    if parcel_zips:
        missing_zips = permit_zips - parcel_zips
        rep.extra["G2"]["permit_zips_not_in_parcels"] = sorted(missing_zips)[:50]
        rep.counts["G2"] = len(missing_zips)

    rep.extra["G3"]["counties"] = dict(counties.most_common(20))
    rep.counts["G3"] = len(counties)
    rep.extra["G3"]["top_counties"] = [c for c, _ in counties.most_common(10)]
    rep.extra["G2"]["cities"] = dict(cities.most_common(20))
    rep.counts["COUNTIES"] = len(counties)
    rep.counts["CITIES"] = len(cities)

    rep.extra["C7"]["abbrev_counts"] = dict(abbr_counts)
    rep.counts["C7"] = sum(abbr_counts.values())

    return n


def readiness(rep, npermits):
    cat_ded = defaultdict(int)
    sev_pts = {"CRITICAL": 20, "HIGH": 10, "MEDIUM": 5, "LOW": 1, "INFO": 0}
    for code, (cat, sev, _) in META.items():
        if rep.counts.get(code, 0) > 0 and sev != "INFO":
            cat_ded[cat] = min(40, cat_ded[cat] + sev_pts[sev])
    scores = {c: max(0, 100 - cat_ded[c]) for c in ("Address",)}
    if "Address" in scores:
        scores["Overall"] = scores["Address"]
    return scores


def write_reports(rep, npermits, out_dir, strict):
    scores = readiness(rep, npermits)

    issues = []
    for code in sorted(META):
        cat, sev, desc = META[code]
        cnt = rep.counts.get(code, 0)
        pct = round(100 * cnt / npermits, 2) if npermits else ""
        issues.append({"check": code, "severity": sev, "count": cnt, "pct": pct,
                       "category": cat, "description": desc,
                       "examples": rep.examples.get(code, []),
                       "extra": rep.extra.get(code, {})})

    crit_remaining = sum(1 for i in issues if i["severity"] == "CRITICAL" and i["count"] > 0)

    payload = {"generated": datetime.utcnow().isoformat(), "permits": npermits,
               "readiness": scores, "issues": issues,
               "top_counties": rep.extra.get("G3", {}).get("top_counties", []),
               "top_cities": rep.extra.get("G2", {}).get("cities", {}),
               "auto_fixes": dict(rep.autofix)}
    with open(os.path.join(out_dir, "quality_report.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)

    pd.DataFrame(rep.manual).to_csv(os.path.join(out_dir, "manual_review.csv"), index=False)

    lines = []
    lines.append("=" * 60)
    lines.append("DATA QUALITY REPORT — TABS Permit Data")
    lines.append("=" * 60)
    lines.append(f"Total permits: {npermits:,}\n")
    lines.append("ISSUE BREAKDOWN")
    lines.append(f"{'Chk':<4}{'Severity':<10}{'Count':>10}{'%':>8}  Description")
    for i in issues:
        lines.append(f"{i['check']:<4}{i['severity']:<10}{i['count']:>10,}{str(i['pct']):>8}  {i['description']}")
    lines.append("\nAUTO-FIX SUMMARY")
    for k, v in rep.autofix.items():
        lines.append(f"  {k}: {v:,} records fixed")
    lines.append("\nPRODUCTION READINESS")
    for k in ("Address", "Overall"):
        if k in scores:
            lines.append(f"  {k+' matching readiness:':<28} {scores[k]:>3} / 100")
    lines.append("\nTOP COUNTIES")
    for c, v in sorted(rep.extra.get("G3", {}).get("counties", {}).items(), key=lambda x: -x[1])[:10]:
        lines.append(f"  {c}: {v:,}")
    lines.append("\nTOP CITIES")
    for c, v in sorted(rep.extra.get("G2", {}).get("cities", {}).items(), key=lambda x: -x[1])[:10]:
        lines.append(f"  {c}: {v:,}")
    lines.append("\nABBREVIATION COUNTS")
    for a, v in sorted(rep.extra.get("C7", {}).get("abbrev_counts", {}).items(), key=lambda x: -x[1]):
        lines.append(f"  {a}: {v:,}")
    txt = "\n".join(lines)
    with open(os.path.join(out_dir, "quality_report.txt"), "w", encoding="utf-8") as f:
        f.write(txt)
    print("\n" + txt)
    return scores, crit_remaining


def main(argv=None):
    ap = argparse.ArgumentParser(description="TABS data quality checker")
    ap.add_argument("--input", required=True, help="Path to tabs.xlsx")
    ap.add_argument("--parcels", required=True, help="Path to parcel.csv")
    ap.add_argument("--output-dir", default="./quality_output")
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(args.output_dir, exist_ok=True)

    rep = Report()

    # Load parcel ZIPs for cross-check
    print("Loading parcels for ZIP cross-ref...")
    pcols = ["PropertyAddressZIP"]
    pzips = set()
    for chunk in pd.read_csv(args.parcels, dtype=str, usecols=pcols, chunksize=CHUNK):
        pzd = chunk["PropertyAddressZIP"].map(_digits)
        pzips.update(pzd[pzd.str.len() >= 5].str[:5].dropna().tolist())
    pzips.discard("")
    print(f"  {len(pzips):,} distinct parcel ZIPs")

    print("Checking tabs data...")
    npermits = check_tabs(args.input, rep, args.output_dir, parcel_zips=pzips)
    print(f"  {npermits:,} permits")

    scores, crit = write_reports(rep, npermits, args.output_dir, args.strict)
    print(f"\nOutputs in {args.output_dir}/")
    if args.strict and crit > 0:
        print(f"STRICT: {crit} CRITICAL issue(s) remain -> exit 1")
        sys.exit(1)


if __name__ == "__main__":
    main()
