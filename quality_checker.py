"""
Data Quality Checker — Travis County Permit <-> Parcel matching pipeline.

Inspects BOTH datasets before matching, detects every known data-quality issue
that causes match failures (checks A1-G3), auto-fixes what is safe, flags the
rest, and emits a production-readiness report.

Usage:
  python quality_checker.py --permits permits.csv --parcels parcels.csv \
      --output-dir ./quality_output [--strict]

Outputs (in --output-dir):
  quality_report.txt | quality_report.json
  auto_fixed_permits.csv | auto_fixed_parcels.csv | manual_review.csv

Permits are streamed in chunks (large file); parcels are loaded fully.
"""

from __future__ import annotations

import os
import re
import csv
import sys
import json
import argparse
from collections import Counter, defaultdict
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pandas as pd
from rapidfuzz import fuzz, process

from utils.legal import subdiv_key

CHUNK = 400_000
MANUAL_CAP = 2000            # max manual-review rows exported per issue
EX = 5                       # examples kept per check

# ---- check metadata: code -> (category, severity, auto_fixable, description) ----
META = {
    "A1": ("APN", "HIGH", "No", "Blank TCAD ID (permit)"),
    "A2": ("APN", "HIGH", "Partial", "Malformed TCAD ID length (not 10 digits)"),
    "A3": ("APN", "MEDIUM", "Yes", "Non-numeric characters in TCAD ID"),
    "A4": ("APN", "LOW", "No", "Duplicate TCAD IDs (expected: many permits/parcel)"),
    "B1": ("APN", "CRITICAL", "No", "Blank ParcelNumberAlternate (parcel)"),
    "B2": ("APN", "HIGH", "No", "ParcelNumberAlternate not 14 digits"),
    "B3": ("APN", "MEDIUM", "No", "Trap column ParcelNumberRaw present"),
    "B4": ("APN", "MEDIUM", "No", "Condo/sub-parcel units (suffix != 0000)"),
    "B5": ("APN", "LOW", "No", "Re-platted parcels (ParcelNumberPrevious set)"),
    "C1": ("Address", "HIGH", "No", "Blank/00000 Original Zip (blocking key)"),
    "C2": ("Address", "MEDIUM", "Yes", "Malformed ZIP (not 5 digits)"),
    "C3": ("Address", "HIGH", "No", "Blank Original Address 1"),
    "C4": ("Address", "MEDIUM", "No", "Missing street number"),
    "C5": ("Address", "LOW", "Yes", "Unit/suite clutter in address"),
    "C6": ("Address", "LOW", "No", "Address range in street number"),
    "C7": ("Address", "LOW", "No", "Un-expanded abbreviations in address"),
    "D1": ("Address", "MEDIUM", "No", "Blank PropertyAddressFull (parcel)"),
    "D2": ("Address", "MEDIUM", "No", "Blank/malformed PropertyAddressZIP (parcel)"),
    "D3": ("Address", "LOW", "No", "Address range in parcel data"),
    "E1": ("Legal", "HIGH", "No", "Blank Property Legal Description"),
    "E2": ("Legal", "LOW", "No", "Very short legal description (<5 chars)"),
    "E3": ("Legal", "MEDIUM", "No", "Unclassified/unparseable legal format"),
    "E4": ("Legal", "LOW", "Yes", "Roman numerals after SEC/PHS"),
    "E5": ("Legal", "MEDIUM", "No", "Condo permit (UNIT/BLDG, no lot)"),
    "F1": ("Legal", "MEDIUM", "No", "Blank structured legal fields (parcel)"),
    "F2": ("Legal", "MEDIUM", "No", "Parcel with no legal data at all"),
    "F3": ("Legal", "LOW", "No", "Lot number format variety"),
    "G1": ("APN", "INFO", "No", "Estimated APN match rate (pre-run)"),
    "G2": ("Address", "MEDIUM", "No", "Permit ZIPs absent from parcels"),
    "G3": ("Legal", "MEDIUM", "No", "Permit subdivisions absent from parcels"),
}

ROMAN = {"II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10}
_RE_ROMAN = re.compile(r"\b(SEC|SECT|SECTION|PHS|PH|PHASE)\s+(VIII|VII|III|II|IX|IV|VI|V|X)\b")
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
        self.extra = defaultdict(dict)        # per-check extra metrics
        self.manual = []                      # manual review rows (capped)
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
                                "issue_code": code, "issue_description": META[code][3],
                                "field_name": field, "field_value": value,
                                "suggested_action": action})


# ---------------------------------------------------------------------------
# Parcel side (full load)
# ---------------------------------------------------------------------------

def check_parcels(parcels_path, rep, out_dir):
    cols = ["ParcelNumberAlternate", "ParcelNumberRaw", "ParcelNumberPrevious",
            "PropertyAddressFull", "PropertyAddressZIP", "LegalSubdivision",
            "LegalBlock1", "LegalLotNumber1", "LegalSection", "LegalPhase",
            "LegalUnit", "LegalDescription"]
    df = _read(parcels_path, cols)
    npar = len(df)
    present = set(df.columns)

    alt = df["ParcelNumberAlternate"] if "ParcelNumberAlternate" in present else pd.Series([""] * npar)
    altd = alt.map(_digits)

    # B1 blank ParcelNumberAlternate
    b1 = alt.map(_blank)
    rep.counts["B1"] = int(b1.sum())
    for v in alt[~b1].head(0):
        pass

    # B2 wrong length (!=14)
    lendist = altd[altd.str.len() > 0].str.len().value_counts().to_dict()
    rep.extra["B2"]["length_buckets"] = {int(k): int(v) for k, v in lendist.items()}
    b2 = (altd.str.len() != 14) & (altd.str.len() > 0)
    rep.counts["B2"] = int(b2.sum())

    # B3 trap column
    if "ParcelNumberRaw" in present:
        rep.counts["B3"] = 1
        rep.extra["B3"]["sample"] = df["ParcelNumberRaw"].dropna().astype(str).head(8).tolist()

    # B4 condo units (suffix != 0000 on 14-digit)
    is14 = altd.str.len() == 14
    condo = is14 & (altd.str[-4:] != "0000")
    rep.counts["B4"] = int(condo.sum())
    if condo.any():
        base = altd[condo].str[:10]
        share = base.value_counts()
        rep.extra["B4"]["bases_with_multiple_units"] = int((share > 1).sum())
        rep.extra["B4"]["top_bases"] = {k: int(v) for k, v in share.head(5).items()}

    # B5 re-platted
    if "ParcelNumberPrevious" in present:
        prev = df["ParcelNumberPrevious"]
        rep.counts["B5"] = int((~prev.map(_blank)).sum())

    # D1 blank PropertyAddressFull
    paf = df.get("PropertyAddressFull", pd.Series([""] * npar))
    rep.counts["D1"] = int(paf.map(_blank).sum())
    # D2 blank/malformed PropertyAddressZIP
    pz = df.get("PropertyAddressZIP", pd.Series([""] * npar))
    pzd = pz.map(_digits)
    rep.counts["D2"] = int((pz.map(_blank) | (pzd.str.len() < 5)).sum())
    # D3 parcel address range
    rep.counts["D3"] = int(paf.fillna("").astype(str).str.match(_RE_RANGE).sum())
    for v in paf[paf.fillna("").astype(str).str.match(_RE_RANGE)].head(EX):
        rep.example("D3", str(v))

    # F1 structured legal nulls + all-blank
    struct = ["LegalSubdivision", "LegalBlock1", "LegalLotNumber1", "LegalSection",
              "LegalPhase", "LegalUnit"]
    blanks = {}
    allblank = pd.Series([True] * npar)
    for c in struct:
        s = df.get(c, pd.Series([""] * npar)).map(_blank)
        blanks[c] = int(s.sum())
        allblank &= s
    rep.extra["F1"]["per_field_blank"] = blanks
    rep.counts["F1"] = int(allblank.sum())
    # F2 no legal at all
    ld = df.get("LegalDescription", pd.Series([""] * npar)).map(_blank)
    rep.counts["F2"] = int((allblank & ld).sum())
    # F3 lot number format
    lot = df.get("LegalLotNumber1", pd.Series([""] * npar)).fillna("").astype(str)
    fmt = Counter()
    nb = lot[lot.str.strip() != ""]
    fmt["numeric"] = int(nb.str.fullmatch(r"\d+").sum())
    fmt["alphanumeric"] = int(nb.str.fullmatch(r"\d+[A-Za-z]").sum())
    fmt["range"] = int(nb.str.contains(r"\d+\s*-\s*\d+").sum())
    fmt["set"] = int(nb.str.contains(r"&|,").sum())
    rep.extra["F3"]["formats"] = dict(fmt)
    rep.counts["F3"] = int(fmt["alphanumeric"] + fmt["range"] + fmt["set"])

    # manual review samples (parcel side, capped)
    if "ParcelNumberAlternate" in present:
        for i in df.index[b1][:MANUAL_CAP]:
            rep.review("B1", str(i), "parcel", "ParcelNumberAlternate", "",
                       "Investigate source extract; parcel cannot match")
        for i in df.index[b2][:MANUAL_CAP]:
            rep.review("B2", str(alt[i]), "parcel", "ParcelNumberAlternate", str(alt[i]),
                       "Wrong length geo id; will never match a permit")

    # parcel cross-dataset sets
    apn10 = set(altd[altd.str.len() >= 10].str[:10])
    apn10.discard("")
    zips = set(pzd[pzd.str.len() >= 5].str[:5])
    subkeys = set(df.get("LegalSubdivision", pd.Series([], dtype=str)).dropna().map(subdiv_key))
    subkeys.discard("")

    # enriched parcel output
    enr = df.copy()
    enr["apn_canonical_10"] = altd.str[:10]
    enr["is_condo_unit"] = condo
    enr.to_csv(os.path.join(out_dir, "auto_fixed_parcels.csv"), index=False)

    return npar, apn10, zips, subkeys


# ---------------------------------------------------------------------------
# Permit side (chunked)
# ---------------------------------------------------------------------------

def check_permits(permits_path, rep, out_dir, apn10, parcel_zips, parcel_subkeys):
    cols = ["Permit Num", "TCAD ID", "Original Address 1", "Original Zip",
            "Property Legal Description"]
    fixed_path = os.path.join(out_dir, "auto_fixed_permits.csv")
    fx = open(fixed_path, "w", newline="", encoding="utf-8")
    fw = csv.writer(fx)
    fw.writerow(["permit_id", "tcad_original", "tcad_fixed", "address_original",
                 "address_clean", "unit_extracted", "zip_original", "zip_fixed",
                 "legal_original", "legal_fixed"])

    tcad_counter = Counter()
    permit_zips = set()
    unique_legals = set()
    g1_match = 0
    n = 0
    abbr_counts = Counter()
    scen_counts = Counter()

    for chunk in _read_iter(permits_path, cols):
        for rec in chunk.to_dict("records"):
            n += 1
            pid = "" if _blank(rec.get("Permit Num")) else str(rec.get("Permit Num")).strip()
            tcad = rec.get("TCAD ID")
            addr = "" if _blank(rec.get("Original Address 1")) else str(rec.get("Original Address 1")).strip()
            zp = rec.get("Original Zip")
            legal = "" if _blank(rec.get("Property Legal Description")) else str(rec.get("Property Legal Description")).strip()

            td = _digits(tcad)
            tlen = len(td)
            # ---- A checks ----
            if _blank(tcad):
                rep.hit("A1"); rep.review("A1", pid, "permit", "TCAD ID", "", "Route to address/legal fallback")
            elif tlen != 10:
                rep.hit("A2")
                bucket = "11+" if tlen >= 11 else str(tlen)
                rep.extra["A2"].setdefault("buckets", Counter())
                rep.extra["A2"]["buckets"][bucket] += 1
                if tlen == 6:
                    rep.review("A2", pid, "permit", "TCAD ID", str(tcad),
                               "CRITICAL: 6-digit = ParcelNumberRaw used by mistake")
            if not _blank(tcad) and str(tcad).strip() != td and td != "":
                rep.hit("A3"); rep.example("A3", str(tcad))
            canon = td[:10] if tlen >= 10 else td
            if canon:
                tcad_counter[canon] += 1
                if canon in apn10:
                    g1_match += 1

            # ---- auto-fixes (A2 7-digit pad, A3 strip, C2 zip, C5 unit, E4 roman) ----
            tcad_fixed = td
            if tlen == 7:
                tcad_fixed = "000" + td; rep.autofix["A2"] += 1
            zd = _digits(zp)
            zip_fixed = zd[:5] if len(zd) >= 5 else zd
            if len(zd) == 9:
                rep.autofix["C2"] += 1
            addr_clean = _RE_UNIT.sub(" ", addr.upper()).strip()
            unit_m = _RE_UNIT.search(addr.upper())
            unit_extracted = unit_m.group(0) if unit_m else ""
            if unit_extracted:
                rep.autofix["C5"] += 1
            legal_fixed = _RE_ROMAN.sub(lambda m: f"{m.group(1)} {ROMAN[m.group(2)]}", legal.upper())
            if legal_fixed != legal.upper():
                rep.autofix["E4"] += 1
            fw.writerow([pid, td_or(tcad), tcad_fixed, addr, addr_clean, unit_extracted,
                         "" if _blank(zp) else str(zp).strip(), zip_fixed, legal, legal_fixed])

            # ---- C checks ----
            if _blank(zp) or zd == "" or zd == "00000" or len(zd) < 5:
                rep.hit("C1"); rep.review("C1", pid, "permit", "Original Zip",
                                          "" if _blank(zp) else str(zp), "Append ZIP from street-to-ZIP table")
            elif len(zd) not in (5, 9):
                rep.hit("C2"); rep.example("C2", str(zp))
            if _blank(rec.get("Original Address 1")):
                rep.hit("C3"); rep.review("C3", pid, "permit", "Original Address 1", "", "Mine Description field")
            elif not re.match(r"^\s*\d", addr):
                rep.hit("C4"); rep.example("C4", addr)
            if unit_extracted:
                rep.hit("C5"); rep.example("C5", addr)
            if _RE_RANGE.match(addr):
                rep.hit("C6"); rep.example("C6", addr)
            up = addr.upper()
            for a, rx in _RE_ABBR.items():
                if rx.search(up):
                    abbr_counts[a] += 1

            # ---- E checks ----
            if _blank(rec.get("Property Legal Description")):
                rep.hit("E1")
            else:
                if len(legal) < 5:
                    rep.hit("E2"); rep.example("E2", legal)
                L = legal.upper()
                if "LOT" in L and re.search(r"\bBLK\b|\bBLOCK\b", L):
                    scen = "LOT_BLOCK_SUBDIV"
                elif "LOT" in L:
                    scen = "LOT_SUBDIV"
                elif "UNIT" in L or "BLDG" in L or "UNT" in L:
                    scen = "CONDO_UNIT"
                elif "ABS" in L or "SURVEY" in L or "SUR " in L:
                    scen = "ABSTRACT_SURVEY"
                elif L.strip():
                    scen = "SUBDIV_ONLY"
                else:
                    scen = "UNCLASSIFIED"
                scen_counts[scen] += 1
                if scen in ("UNCLASSIFIED",):
                    rep.hit("E3"); rep.example("E3", legal)
                if _RE_ROMAN.search(L):
                    rep.hit("E4")
                if ("UNIT" in L or "BLDG" in L) and "LOT" not in L:
                    rep.hit("E5")
                # subdivision key for G3 (dedupe via unique legal)
                if legal not in unique_legals:
                    unique_legals.add(legal)
            permit_zips.add(zd[:5] if len(zd) >= 5 else "")
        print(f"  permits scanned: {n:,}")
    fx.close()

    # ---- A4 duplicates ----
    dups = {k: v for k, v in tcad_counter.items() if v > 1 and k}
    rep.counts["A4"] = sum(dups.values())
    rep.extra["A4"]["top20"] = dict(Counter(dups).most_common(20))
    rep.extra["A2"]["buckets"] = dict(rep.extra["A2"].get("buckets", {}))
    rep.extra["C7"]["abbrev_counts"] = dict(abbr_counts)
    rep.counts["C7"] = sum(abbr_counts.values())
    rep.extra["E3"]["scenarios"] = dict(scen_counts)

    # ---- G1 ----
    rep.extra["G1"]["estimated_apn_match_pct"] = round(100 * g1_match / n, 2) if n else 0
    # ---- G2 ----
    permit_zips.discard("")
    missing_zips = permit_zips - parcel_zips
    rep.extra["G2"]["permit_zips_not_in_parcels"] = sorted(missing_zips)[:50]
    rep.counts["G2"] = len(missing_zips)
    # ---- G3 (subdivision overlap, on unique permit legals) ----
    permit_subkeys = set()
    for lt in unique_legals:
        L = lt.upper()
        # strip lot/blk/sec/phs tokens to leave the subdivision name
        name = re.sub(r"\bLOTS?\s+\S+|\bBLK\b|\bBLOCK\b\s+\S+|\bSEC\S*\s+\S+|\bPH\S*\s+\S+", " ", L)
        k = subdiv_key(name)
        if k:
            permit_subkeys.add(k)
    no_match = 0
    parcel_list = list(parcel_subkeys)
    for k in permit_subkeys:
        if k in parcel_subkeys:
            continue
        hit = process.extractOne(k, parcel_list, scorer=fuzz.token_sort_ratio, score_cutoff=80) if parcel_list else None
        if not hit:
            no_match += 1
    rep.extra["G3"]["permit_subdivisions"] = len(permit_subkeys)
    rep.extra["G3"]["no_parcel_match"] = no_match
    rep.counts["G3"] = no_match

    return n


def td_or(v):
    return "" if v is None or isinstance(v, float) else str(v)


# ---------------------------------------------------------------------------
# IO helpers
# ---------------------------------------------------------------------------

def _read(path, cols):
    usecols = lambda c: c in cols
    if path.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(path, dtype=str)
        return df[[c for c in cols if c in df.columns]]
    return pd.read_csv(path, dtype=str, usecols=usecols)


def _read_iter(path, cols):
    if path.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(path, dtype=str)
        df = df[[c for c in cols if c in df.columns]]
        for i in range(0, len(df), CHUNK):
            yield df.iloc[i:i + CHUNK]
    else:
        for chunk in pd.read_csv(path, dtype=str, usecols=lambda c: c in cols, chunksize=CHUNK):
            yield chunk


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def readiness(rep, npermits, nparcels):
    cat_ded = defaultdict(int)
    sev_pts = {"CRITICAL": 20, "HIGH": 10, "MEDIUM": 5, "LOW": 1, "INFO": 0}
    for code, (cat, sev, _, _) in META.items():
        if rep.counts.get(code, 0) > 0 and sev != "INFO" and code not in ("A4", "B3"):
            cat_ded[cat] = min(40, cat_ded[cat] + sev_pts[sev])
    scores = {c: max(0, 100 - cat_ded[c]) for c in ("APN", "Address", "Legal")}
    scores["Overall"] = round(sum(scores[c] for c in ("APN", "Address", "Legal")) / 3)
    return scores


def write_reports(rep, npermits, nparcels, out_dir, strict):
    scores = readiness(rep, npermits, nparcels)
    g1 = rep.extra["G1"].get("estimated_apn_match_pct", 0)

    issues = []
    for code in sorted(META):
        cat, sev, af, desc = META[code]
        cnt = rep.counts.get(code, 0)
        denom = nparcels if cat == "APN" and code.startswith("B") or code.startswith(("D", "F")) else npermits
        pct = round(100 * cnt / denom, 2) if denom and code not in ("G1",) else ""
        issues.append({"check": code, "severity": sev, "count": cnt, "pct": pct,
                       "category": cat, "auto_fixable": af, "fix_applied": rep.autofix.get(code, 0),
                       "description": desc, "examples": rep.examples.get(code, []),
                       "extra": rep.extra.get(code, {})})

    crit_remaining = sum(1 for i in issues if i["severity"] == "CRITICAL" and i["count"] > 0)

    # JSON
    payload = {"generated": datetime.utcnow().isoformat(), "permits": npermits,
               "parcels": nparcels, "readiness": scores,
               "estimated_apn_match_pct": g1, "issues": issues,
               "auto_fixes": dict(rep.autofix)}
    with open(os.path.join(out_dir, "quality_report.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)

    # manual review CSV
    pd.DataFrame(rep.manual).to_csv(os.path.join(out_dir, "manual_review.csv"), index=False)

    # TXT
    lines = []
    lines.append("=" * 70)
    lines.append("DATA QUALITY REPORT — Permit <-> Parcel pipeline")
    lines.append("=" * 70)
    lines.append(f"Total permits: {npermits:,}\nTotal parcels: {nparcels:,}\n")
    lines.append(f"Estimated APN match rate (pre-run): {g1}%  (benchmark ~85%)\n")
    lines.append("ISSUE BREAKDOWN")
    lines.append(f"{'Chk':<4}{'Severity':<10}{'Count':>10}{'%':>8}  {'AutoFix':<8} Description")
    for i in issues:
        lines.append(f"{i['check']:<4}{i['severity']:<10}{i['count']:>10,}{str(i['pct']):>8}  "
                     f"{i['auto_fixable']:<8} {i['description']}")
    lines.append("\nAUTO-FIX SUMMARY")
    for k, v in rep.autofix.items():
        lines.append(f"  {k}: {v:,} records fixed")
    lines.append("\nPRODUCTION READINESS")
    for k in ("APN", "Address", "Legal", "Overall"):
        lines.append(f"  {k+' matching readiness:':<28} {scores[k]:>3} / 100")
    lines.append("\nKEY EXTRAS")
    if rep.extra.get("A2", {}).get("buckets"):
        lines.append(f"  A2 TCAD length buckets: {rep.extra['A2']['buckets']}")
    if "B4" in rep.extra:
        lines.append(f"  B4 condo bases w/ multiple units: {rep.extra['B4'].get('bases_with_multiple_units')}")
    if "E3" in rep.extra:
        lines.append(f"  E3 legal scenarios: {rep.extra['E3'].get('scenarios')}")
    lines.append(f"  G2 permit ZIPs absent from parcels: {rep.counts.get('G2')}")
    lines.append(f"  G3 permit subdivisions with no parcel match: {rep.counts.get('G3')}")
    lines.append("\nPRIORITIZED FIXES")
    pri = sorted([i for i in issues if i["count"] > 0 and i["severity"] in ("CRITICAL", "HIGH")],
                 key=lambda x: x["count"], reverse=True)
    for r, i in enumerate(pri[:6], 1):
        lines.append(f"  Priority {r} [{i['severity']}] {i['description']} - {i['count']:,} records "
                     f"(auto-fix: {i['auto_fixable']})")
    txt = "\n".join(lines)
    with open(os.path.join(out_dir, "quality_report.txt"), "w", encoding="utf-8") as f:
        f.write(txt)
    print("\n" + txt)
    return scores, crit_remaining


def main(argv=None):
    ap = argparse.ArgumentParser(description="Permit/parcel data quality checker")
    ap.add_argument("--permits", required=True)
    ap.add_argument("--parcels", required=True)
    ap.add_argument("--output-dir", default="./quality_output")
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args(argv)
    os.makedirs(args.output_dir, exist_ok=True)

    rep = Report()
    print("Checking parcels ...")
    nparcels, apn10, pzips, psubs = check_parcels(args.parcels, rep, args.output_dir)
    print(f"  {nparcels:,} parcels")
    print("Checking permits (streaming) ...")
    npermits = check_permits(args.permits, rep, args.output_dir, apn10, pzips, psubs)

    scores, crit = write_reports(rep, npermits, nparcels, args.output_dir, args.strict)
    print(f"\nOutputs in {args.output_dir}/")
    if args.strict and crit > 0:
        print(f"STRICT: {crit} CRITICAL issue(s) remain -> exit 1")
        sys.exit(1)


if __name__ == "__main__":
    main()
