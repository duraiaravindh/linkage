"""
Multi-source ADDRESS + OWNER NAME signal evaluator.

Match flow per record:
  Stage 1 — Address cascade  (ZIP+NUM → NUM+NAME → NUM_ONLY)
              ├─ MATCHED         → tier: "address_matched"
              └─ UNMATCHED
                  Stage 2 — Owner Name rescue (only if source has owner_field)
                              ├─ RESCUED     → tier: "owner_rescued"
                              └─ STILL UNMATCHED → tier: "unmatched"

Supported sources (configured in SOURCES list):
  - permits      : permit_number | address | zip
  - ext_address  : address | city | county | state | zip | owner_name
  - (add more via SourceConfig)

Each source produces a 3-sheet Excel report:
  Sheet 1 — Address Matched   (green tab)
  Sheet 2 — Owner Rescued     (orange tab)
  Sheet 3 — Unmatched         (red tab)
  Sheet 4 — Summary

Run from project root:
    python -m scripts.run_address_match
    python -m scripts.run_address_match --source permits
    python -m scripts.run_address_match --source ext_address
    python -m scripts.run_address_match --no-owner
"""

import argparse
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable, Iterator, List, Optional

sys.path.insert(
    0,
    os.path.dirname(
        os.path.dirname(
            os.path.abspath(__file__)
        )
    )
)

from rapidfuzz import fuzz

from utils.signal_eval import (
    read_parcels,
    iter_permits,
    write_signal_report,
    Collector,
    OUTPUT,
    s
)
# Canonical normalization (single source of truth, tested in
# tests/test_address.py). De-dups the old local clean_address/clean_owner/_norm
# and brings highway normalization + the empty-name fallback + the SAFE
# (token_sort-only) owner scorer into this matcher.
from utils.address import clean_owner, safe_owner_score, norm_address as _norm

# --------------------------------------------------
# GLOBAL THRESHOLDS
# (can be overridden per-source via SourceConfig)
# --------------------------------------------------

DEFAULT_NAME_THRESHOLD     = 88   # ZIP+NUM and NUM+NAME match threshold
DEFAULT_NUM_ONLY_THRESHOLD = 95   # Tighter threshold when no ZIP/name context
EXT_NAME_THRESHOLD         = 92   # Raised for address-only sources (no TCAD ID
                                  # or legal desc to catch bad matches downstream)
OWNER_THRESHOLD            = 90   # Owner name rescue threshold (hardened)
#
# Owner threshold notes:
#   safe_owner_score already requires 2-token names sharing >=2 tokens and uses
#   token_sort only, so subset false positives (ROBERT PALMER<->ROBERT) score 0.
#   90 is the floor on top of that for the surviving fuzzy variation.

# --------------------------------------------------
# PARCEL COLUMNS  — added OwnerName for rescue stage
# --------------------------------------------------

PARCEL_COLS = [
    "ParcelNumberAlternate",
    "ParcelNumberRaw",
    "PropertyAddressFull",
    "PropertyAddressZIP",
    "PartyOwner1NameFull",
    "PropertyLatitude",
    "PropertyLongitude",
]

# --------------------------------------------------
# NORMALIZATION
# clean_address / clean_owner / norm_address (_norm) now live in utils.address
# (single source of truth, covered by tests/test_address.py).
# --------------------------------------------------


# --------------------------------------------------
# MATCHING ENGINE  (shared by all sources)
# --------------------------------------------------

def best_match(p_name: str, candidates: list):
    """
    Score street name against a list of (parcel_name, parcel_full, parcel_num_alt, parcel_num_raw, parcel_owner, lat, lon).

    Uses token_sort + token_set only.
    Returns (best_score, best_addr, parcel_num_alt, parcel_num_raw, parcel_owner, lat, lon).
    """
    best_score = 0
    best_addr  = ""
    best_num_alt = ""
    best_num_raw = ""
    best_owner = ""
    best_lat = ""
    best_lon = ""
    for cand_name, cand_full, cand_num_alt, cand_num_raw, cand_owner, cand_lat, cand_lon in candidates:
        score = max(
            fuzz.token_sort_ratio(p_name, cand_name),
            fuzz.token_set_ratio(p_name, cand_name)
        )
        if score > best_score:
            best_score   = score
            best_addr    = cand_full
            best_num_alt = cand_num_alt
            best_num_raw = cand_num_raw
            best_owner   = cand_owner
            best_lat     = cand_lat
            best_lon     = cand_lon
    return best_score, best_addr, best_num_alt, best_num_raw, best_owner, best_lat, best_lon


def best_match_owner(src_owner_clean: str, candidates: list):
    """
    Score source owner name against (parcel_owner_clean, parcel_owner_raw,
    parcel_full_addr, parcel_num_alt, parcel_num_raw, lat, lon) candidates.

    Returns (best_score, matched_owner_raw, matched_parcel_addr, parcel_num_alt, parcel_num_raw, lat, lon).
    """
    best_score       = 0
    best_owner_raw   = ""
    best_parcel_addr = ""
    best_num_alt     = ""
    best_num_raw     = ""
    best_lat         = ""
    best_lon         = ""

    for cand_clean, cand_raw, cand_addr, cand_num_alt, cand_num_raw, cand_lat, cand_lon in candidates:
        # SAFE scorer: token_sort only + requires real 2-token names sharing >=2
        # tokens. Rejects the token_set subset inflation (ROBERT PALMER<->ROBERT).
        score = safe_owner_score(src_owner_clean, cand_clean)
        if score > best_score:
            best_score       = score
            best_owner_raw   = cand_raw
            best_parcel_addr = cand_addr
            best_num_alt     = cand_num_alt
            best_num_raw     = cand_num_raw
            best_lat         = cand_lat
            best_lon         = cand_lon

    return best_score, best_owner_raw, best_parcel_addr, best_num_alt, best_num_raw, best_lat, best_lon


def run_cascade(
    p_num: str,
    p_name: str,
    zip5: str,
    by_block: dict,
    by_num_name: dict,
    by_num: dict,
    name_threshold: int,
    num_only_threshold: int,
):
    """3-level address cascade. Returns (best_score, best_addr, match_method, matched, parcel_num_alt, parcel_num_raw, parcel_owner, lat, lon)."""
    best_score   = 0
    best_addr    = ""
    match_method = ""
    best_num_alt = ""
    best_num_raw = ""
    best_parcel_owner = ""
    best_lat = ""
    best_lon = ""

    # Level 1 — ZIP + street number
    candidates = by_block.get((zip5, p_num), [])
    score, addr, num_alt, num_raw, parcel_owner, lat, lon = best_match(p_name, candidates)
    if score > best_score:
        best_score, best_addr, best_num_alt, best_num_raw, best_parcel_owner, best_lat, best_lon, match_method = score, addr, num_alt, num_raw, parcel_owner, lat, lon, "ZIP+NUM"

    # Level 2 — street number + street name (no ZIP)
    if best_score < name_threshold:
        candidates = by_num_name.get((p_num, p_name), [])
        score, addr, num_alt, num_raw, parcel_owner, lat, lon = best_match(p_name, candidates)
        if score > best_score:
            best_score, best_addr, best_num_alt, best_num_raw, best_parcel_owner, best_lat, best_lon, match_method = score, addr, num_alt, num_raw, parcel_owner, lat, lon, "NUM+NAME"

    # Level 3 — street number only (tighter threshold)
    if best_score < name_threshold:
        candidates = by_num.get(p_num, [])
        score, addr, num_alt, num_raw, parcel_owner, lat, lon = best_match(p_name, candidates)
        if score > best_score:
            best_score, best_addr, best_num_alt, best_num_raw, best_parcel_owner, best_lat, best_lon, match_method = score, addr, num_alt, num_raw, parcel_owner, lat, lon, "NUM_ONLY"

    if match_method == "NUM_ONLY":
        matched = bool(p_num) and best_score >= num_only_threshold
    else:
        matched = bool(p_num) and best_score >= name_threshold

    return best_score, best_addr, match_method, matched, best_num_alt, best_num_raw, best_parcel_owner, best_lat, best_lon


def run_owner_rescue(
    src_owner_raw: str,
    by_owner: dict,
    owner_threshold: int,
):
    """
    Try to rescue an address-unmatched record via owner name.

    Blocking key = first word of cleaned owner name, keeping the scan set
    small. Falls back to last token if first-word block is empty (handles
    'SMITH JOHN' finding 'JOHN SMITH' keyed under 'JOHN').

    Returns (owner_score, matched_owner_raw, matched_parcel_addr, parcel_num_alt, parcel_num_raw, lat, lon, rescued).
    """
    src_clean = clean_owner(src_owner_raw)
    if not src_clean:
        return 0, "", "", "", "", "", "", False

    tokens     = src_clean.split()
    candidates = by_owner.get(tokens[0], [])

    # fallback: try last token as blocking key (reversed name order)
    if not candidates and len(tokens) > 1:
        candidates = by_owner.get(tokens[-1], [])

    if not candidates:
        return 0, "", "", "", "", "", "", False

    score, owner_raw, parcel_addr, num_alt, num_raw, lat, lon = best_match_owner(src_clean, candidates)
    rescued = score >= owner_threshold

    return score, owner_raw, parcel_addr, num_alt, num_raw, lat, lon, rescued


# --------------------------------------------------
# SOURCE CONFIGURATION
# --------------------------------------------------

@dataclass
class SourceConfig:
    """
    Describes one input source and how to extract address fields from it.

    Fields
    ------
    name               : short identifier used in reports and CLI --source flag
    cols               : columns to pull from the source file / table
    reader             : callable(cols) -> Iterator[dict]
    id_field           : column name for the record's unique ID
    address_field      : column name containing the street address
    zip_field          : column name containing the ZIP code
    owner_field        : column containing owner/contact name; None = no rescue
    county_field       : optional — used to pre-filter non-Travis records
    target_county      : county value to KEEP (case-insensitive); others skipped
    name_threshold     : override DEFAULT_NAME_THRESHOLD for this source
    num_only_threshold : override DEFAULT_NUM_ONLY_THRESHOLD for this source
    owner_threshold    : override OWNER_THRESHOLD for this source
    report_label       : human-readable label in the Excel report
    output_file        : filename written into OUTPUT directory
    extra_row_fields   : additional fields to carry through into the output row
                         list of (output_col, source_col) tuples
    """
    name               : str
    cols               : List[str]
    reader             : Callable
    id_field           : str
    address_field      : str
    zip_field          : str
    owner_field        : Optional[str]  = None   # None → owner rescue disabled
    county_field       : Optional[str]  = None
    target_county      : str            = "travis"
    name_threshold     : int            = DEFAULT_NAME_THRESHOLD
    num_only_threshold : int            = DEFAULT_NUM_ONLY_THRESHOLD
    owner_threshold    : int            = OWNER_THRESHOLD
    report_label       : str            = ""
    output_file        : str            = ""
    extra_row_fields   : List[tuple]    = field(default_factory=list)

    def __post_init__(self):
        if not self.report_label:
            self.report_label = self.name.replace("_", " ").title()
        if not self.output_file:
            self.output_file = f"address_matches_{self.name}.xlsx"


# --------------------------------------------------
# SOURCE-SPECIFIC READERS
# --------------------------------------------------

def iter_new_source(cols: List[str]) -> Iterator[dict]:
    """
    Reader for the external address-only source.
    Expects a file resolvable by signal_eval conventions, e.g.
    DATA_DIR/ext_address.csv  (adjust path logic as needed).

    The file must contain: address, city, county, state, zip, owner_name
    """
    import pandas as pd

    # ---- adjust this path to wherever your new source file lives ----
    src_path = os.path.join(
        os.environ.get("DATA_DIR", "data"),
        "ext_address.csv"           # <-- change filename here
    )

    if not os.path.exists(src_path):
        raise FileNotFoundError(
            f"New source file not found: {src_path}\n"
            f"Set DATA_DIR env var or update the path in iter_new_source()."
        )

    df = pd.read_csv(
        src_path, dtype=str,
        usecols=lambda c: c.lower() in [x.lower() for x in cols]
    )
    # normalise column names to lowercase so matching is case-insensitive
    df.columns = df.columns.str.lower()

    for row in df.itertuples(index=True, name=None):
        idx    = row[0]
        record = {col: (row[i + 1] if i + 1 < len(row) else "")
                  for i, col in enumerate(df.columns)}
        record["_row_idx"] = idx     # synthetic ID if source has none
        yield record


# --------------------------------------------------
# SOURCES REGISTRY
# --------------------------------------------------

SOURCES: List[SourceConfig] = [

    # ---- PERMITS -------------------------------------------------------
    # Permits have owner_name in extended_data JSON
    SourceConfig(
        name               = "permits",
        cols               = ["permit_number", "address", "zip", "owner_name"],
        reader             = iter_permits,
        id_field           = "permit_number",
        address_field      = "address",
        zip_field          = "zip",
        owner_field        = "owner_name",
        county_field       = None,
        name_threshold     = DEFAULT_NAME_THRESHOLD,
        num_only_threshold = DEFAULT_NUM_ONLY_THRESHOLD,
        owner_threshold    = OWNER_THRESHOLD,
        report_label       = "Permits",
        output_file        = "address_matches_permits.xlsx",
        extra_row_fields   = [],
    ),

    # ---- NEW EXTERNAL ADDRESS SOURCE -----------------------------------
    # Has address + owner_name → full address cascade + owner rescue
    SourceConfig(
        name               = "ext_address",
        cols               = ["address", "city", "county", "state", "zip", "owner_name"],
        reader             = iter_new_source,
        id_field           = "_row_idx",
        address_field      = "address",
        zip_field          = "zip",
        owner_field        = "owner_name",      # owner rescue enabled
        county_field       = "county",
        target_county      = "travis",
        name_threshold     = EXT_NAME_THRESHOLD,
        num_only_threshold = DEFAULT_NUM_ONLY_THRESHOLD,
        owner_threshold    = OWNER_THRESHOLD,
        report_label       = "External Address Source",
        output_file        = "address_matches_ext_address.xlsx",
        extra_row_fields   = [
            ("source_city",   "city"),
            ("source_state",  "state"),
            ("source_county", "county"),
        ],
    ),

    # ---- ADD MORE SOURCES HERE -----------------------------------------
    # SourceConfig(
    #     name          = "servicer",
    #     cols          = ["loan_id", "property_address", "property_zip", "borrower_name"],
    #     reader        = iter_servicer,
    #     id_field      = "loan_id",
    #     address_field = "property_address",
    #     zip_field     = "property_zip",
    #     owner_field   = "borrower_name",   # rescue unmatched via borrower name
    #     ...
    # ),
]


# --------------------------------------------------
# PARCEL INDEX  (built once, shared across all sources)
# --------------------------------------------------

def build_parcel_index(parcels):
    """
    Builds address index (3 dicts) AND owner name index from parcel data.

    Address dicts  
    ─────────────
    by_block    : (zip5, street_number) -> [(street_name, full_addr, parcel_num_alt, parcel_num_raw, parcel_owner, lat, lon), ...]
    by_num_name : (street_number, street_name) -> [...]
    by_num      : street_number -> [...]

    Owner dict  
    ──────────
    by_owner    : first_word_of_cleaned_owner -> [
                      (owner_clean, owner_raw, full_addr, parcel_num_alt, parcel_num_raw, lat, lon), ...
                  ]
    Keyed on first significant word so scan set stays small.
    """
    by_block    = defaultdict(list)
    by_num_name = defaultdict(list)
    by_num      = defaultdict(list)
    by_owner    = defaultdict(list)   # NEW

    for rec in parcels.to_dict("records"):

        # address index (unchanged)
        num, name, full = _norm(rec.get("PropertyAddressFull"))
        zip5 = s(rec.get("PropertyAddressZIP"))[:5]

        if not num:
            continue

        # Extract additional parcel fields for output
        parcel_num_alt = s(rec.get("ParcelNumberAlternate", ""))
        parcel_num_raw = s(rec.get("ParcelNumberRaw", ""))
        parcel_owner   = s(rec.get("PartyOwner1NameFull", ""))
        lat            = s(rec.get("PropertyLatitude", ""))
        lon            = s(rec.get("PropertyLongitude", ""))

        entry = (name, full, parcel_num_alt, parcel_num_raw, parcel_owner, lat, lon)
        by_block[(zip5, num)].append(entry)
        by_num_name[(num, name)].append(entry)
        by_num[num].append(entry)

        # owner index (new) - include lat/lon for output
        owner_raw   = s(rec.get("PartyOwner1NameFull", ""))
        owner_clean = clean_owner(owner_raw)
        if owner_clean:
            first_word = owner_clean.split()[0]
            by_owner[first_word].append((owner_clean, owner_raw, full, parcel_num_alt, parcel_num_raw, lat, lon))

    return by_block, by_num_name, by_num, by_owner


# --------------------------------------------------
# TIERED COLLECTOR  (replaces Collector for tiered output)
# --------------------------------------------------

class TieredCollector:
    """
    Separates results into three tiers:
      address_matched — passed the address cascade
      owner_rescued   — failed address, passed owner name rescue
      unmatched       — failed both stages
    """

    def __init__(self):
        self.address_matched : List[dict] = []
        self.owner_rescued   : List[dict] = []
        self.unmatched       : List[dict] = []

    def add(self, row: dict, tier: str):
        if tier == "address_matched":
            self.address_matched.append(row)
        elif tier == "owner_rescued":
            self.owner_rescued.append(row)
        else:
            self.unmatched.append(row)

    def summary(self, elapsed: float) -> str:
        addr_n  = len(self.address_matched)
        own_n   = len(self.owner_rescued)
        unmatch = len(self.unmatched)
        total   = addr_n + own_n + unmatch
        total_matched = addr_n + own_n
        lines = [
            f"  Total processed : {total:>10,}",
            f"  Address matched : {addr_n:>10,}  ({addr_n / max(total, 1) * 100:.1f}%)",
            f"  Owner rescued   : {own_n:>10,}  ({own_n / max(total, 1) * 100:.1f}%)",
            f"  Unmatched       : {unmatch:>10,}  ({unmatch / max(total, 1) * 100:.1f}%)",
            f"  ----------------------------------------",
            f"  Combined match  : {total_matched:>10,}  ({total_matched / max(total, 1) * 100:.1f}%)",
            f"  Elapsed         : {elapsed:.1f}s",
        ]
        return "\n".join(lines)


# --------------------------------------------------
# TIERED EXCEL REPORT WRITER
# --------------------------------------------------

def write_tiered_report(
    label: str,
    filepath: str,
    tc: TieredCollector,
    summary: str,
):
    """
    Write a 4-sheet Excel workbook:
      Address Matched (green) / Owner Rescued (orange) / Unmatched (red) / Summary (blue)
    """
    import pandas as pd
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils.dataframe import dataframe_to_rows

    wb = Workbook()
    # remove the default blank sheet
    wb.remove(wb.active)

    def _sheet(title, data, tab_color):
        ws = wb.create_sheet(title=title)
        ws.sheet_properties.tabColor = tab_color
        if not data:
            ws.append(["No records in this tier."])
            return
        df = pd.DataFrame(data)
        hdr_fill = PatternFill("solid", fgColor="1F4E79")
        hdr_font = Font(color="FFFFFF", bold=True)
        for r_idx, row in enumerate(dataframe_to_rows(df, index=False, header=True), 1):
            ws.append(row)
            if r_idx == 1:
                for cell in ws[r_idx]:
                    cell.fill      = hdr_fill
                    cell.font      = hdr_font
                    cell.alignment = Alignment(horizontal="center")
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = max(
                len(str(col[0].value or "")), 14
            )

    _sheet("Address Matched", tc.address_matched, "70AD47")  # green
    _sheet("Owner Rescued",   tc.owner_rescued,   "ED7D31")  # orange
    _sheet("Unmatched",       tc.unmatched,       "FF0000")  # red

    # Summary sheet
    ws_sum = wb.create_sheet(title="Summary")
    ws_sum.sheet_properties.tabColor = "4472C4"
    ws_sum["A1"] = f"{label} - Match Summary"
    ws_sum["A1"].font = Font(bold=True, size=13)
    for i, line in enumerate(summary.splitlines(), start=3):
        ws_sum[f"A{i}"] = line.strip()
    ws_sum.column_dimensions["A"].width = 50

    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    wb.save(filepath)


# --------------------------------------------------
# SINGLE-SOURCE MATCHING LOOP
# --------------------------------------------------

def process_source(
    cfg: SourceConfig,
    by_block: dict,
    by_num_name: dict,
    by_num: dict,
    by_owner: dict,       # NEW parameter
    enable_owner: bool,   # NEW parameter
    t0: float,
):
    """
    Iterate over one source, run address cascade then optional owner rescue.
    Returns (TieredCollector, summary_str).
    """
    tc = TieredCollector()
    n  = 0
    skipped_county = 0

    owner_on = enable_owner and cfg.owner_field is not None
    print(f"\n[{cfg.report_label}] Starting...  owner rescue: {'ON' if owner_on else 'OFF'}")

    for rec in cfg.reader(cfg.cols):

        n += 1

        # ------ county pre-filter ------
        if cfg.county_field:
            county_val = s(rec.get(cfg.county_field, "")).lower().strip()
            if county_val and county_val != cfg.target_county.lower():
                skipped_county += 1
                continue

        # ------ extract fields ---------
        rid       = s(rec.get(cfg.id_field, n))
        addr      = rec.get(cfg.address_field, "")
        zip5      = s(rec.get(cfg.zip_field, ""))[:5]
        owner_raw = s(rec.get(cfg.owner_field, "")) if cfg.owner_field else ""

        p_num, p_name, p_full = _norm(addr)

        # ------ Stage 1: address cascade ------
        best_score, best_addr, match_method, matched, best_num_alt, best_num_raw, best_parcel_owner, best_lat, best_lon = run_cascade(
            p_num          = p_num,
            p_name         = p_name,
            zip5           = zip5,
            by_block       = by_block,
            by_num_name    = by_num_name,
            by_num         = by_num,
            name_threshold = cfg.name_threshold,
            num_only_threshold = cfg.num_only_threshold,
        )

        # ------ build output row -------
        row = {
            "source"               : cfg.name,
            "record_id"            : rid,
            "input_address"        : p_full,
            "input_owner"          : owner_raw,
            "input_city"           : s(rec.get("city", "")),
            "input_county"         : s(rec.get("county", "")),
            "input_street_address" : s(rec.get("address", "")),
            # address signal columns
            "addr_parcel_address"  : best_addr,
            "addr_parcel_num_alt"  : best_num_alt,
            "addr_parcel_num_raw"  : best_num_raw,
            "addr_parcel_owner"    : best_parcel_owner,
            "addr_parcel_lat"      : best_lat,
            "addr_parcel_lon"      : best_lon,
            "addr_score"           : round(best_score),
            "addr_method"          : match_method,
            # owner signal columns (populated below if rescue runs)
            "owner_parcel_address" : "",
            "owner_parcel_owner"   : "",
            "owner_score"          : 0,
            # final verdict
            "match_tier"           : "",
        }

        # carry any extra source-specific fields
        for out_col, src_col in cfg.extra_row_fields:
            row[out_col] = s(rec.get(src_col, ""))

        # ------ Stage 1 verdict ------
        if matched:
            row["match_tier"] = "address_matched"
            tc.add(row, "address_matched")

        # ------ Stage 2: owner name rescue (address-unmatched only) ------
        elif owner_on and owner_raw:
            own_score, own_raw, own_addr, own_num_alt, own_num_raw, own_lat, own_lon, rescued = run_owner_rescue(
                src_owner_raw  = owner_raw,
                by_owner       = by_owner,
                owner_threshold= cfg.owner_threshold,
            )
            row["owner_parcel_address"] = own_addr
            row["owner_parcel_owner"]   = own_raw
            row["owner_parcel_num_alt"] = own_num_alt
            row["owner_parcel_num_raw"] = own_num_raw
            row["owner_parcel_lat"]     = own_lat
            row["owner_parcel_lon"]     = own_lon
            row["owner_score"]          = round(own_score)

            if rescued:
                row["match_tier"] = "owner_rescued"
                tc.add(row, "owner_rescued")
            else:
                row["match_tier"] = "unmatched"
                tc.add(row, "unmatched")

        else:
            row["match_tier"] = "unmatched"
            tc.add(row, "unmatched")

        if n % 400_000 == 0:
            print(
                f"  {n:,} records  "
                f"addr={len(tc.address_matched):,}  "
                f"rescued={len(tc.owner_rescued):,}  "
                f"({time.time()-t0:.0f}s)"
            )

    if skipped_county:
        print(f"  Skipped {skipped_county:,} non-{cfg.target_county} records")

    summary = tc.summary(time.time() - t0)
    print(f"[{cfg.report_label}] Done - {n:,} processed")
    print(summary)

    return tc, summary


# --------------------------------------------------
# MAIN
# --------------------------------------------------

def main():

    parser = argparse.ArgumentParser(
        description="Multi-source address + owner name match against TCAD parcel index"
    )
    parser.add_argument(
        "--source",
        choices=[cfg.name for cfg in SOURCES] + ["all"],
        default="all",
        help="Which source to run (default: all)"
    )
    parser.add_argument(
        "--no-owner",
        action="store_true",
        help="Disable owner name rescue stage (address cascade only)"
    )
    args = parser.parse_args()

    enable_owner = not args.no_owner
    t0 = time.time()

    # ---- Build parcel index ONCE ----
    print("Indexing parcels...")
    parcels = read_parcels(PARCEL_COLS)
    by_block, by_num_name, by_num, by_owner = build_parcel_index(parcels)
    print(f"  {len(by_block):,} ZIP+NUM blocks")
    print(
        f"  {sum(len(v) for v in by_owner.values()):,} owner index entries"
        f"  ({time.time()-t0:.1f}s)"
    )

    # ---- Determine which sources to run ----
    active_sources = (
        SOURCES if args.source == "all"
        else [cfg for cfg in SOURCES if cfg.name == args.source]
    )

    # ---- Run each source ----
    all_summaries = {}

    for cfg in active_sources:
        tc, summary = process_source(
            cfg          = cfg,
            by_block     = by_block,
            by_num_name  = by_num_name,
            by_num       = by_num,
            by_owner     = by_owner,
            enable_owner = enable_owner,
            t0           = t0,
        )
        all_summaries[cfg.name] = summary

        out_path = os.path.join(OUTPUT, cfg.output_file)
        write_tiered_report(cfg.report_label, out_path, tc, summary)
        print(f"  -> Written: {cfg.output_file}")

    # ---- Combined summary ----
    if len(active_sources) > 1:
        print("\n" + "=" * 52)
        print("COMBINED SUMMARY")
        print("=" * 52)
        for name, summ in all_summaries.items():
            print(f"\n[{name}]")
            print(summ)

    print(f"\nTotal elapsed: {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()