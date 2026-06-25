"""
Categorize EVERY address street-name mismatch into a specific failure type, with
counts + recoverability + examples. A mismatch = a parcel exists at the same
(ZIP, street number) but the street name scored < 88.

Categories (recoverable = a normalization rule would safely fix it):
  HALF_ADDRESS        '1/2 X'  vs 'X'                       -> recoverable
  DIRECTIONAL_DROP    'WEST X' vs 'X'                       -> recoverable
  DIRECTIONAL_CONFLICT'NORTH X' vs 'SOUTH X' (diff streets) -> NOT
  SUFFIX_MISSING      'X' vs 'X DRIVE'                      -> recoverable
  SUFFIX_CONFLICT     'X COVE' vs 'X DRIVE' (diff streets)  -> NOT (risky)
  SAINT               'ST EDWARDS' vs 'SAINT EDWARDS'       -> recoverable
  HIGHWAY             'IH 35 SVRD NB' vs 'INTERSTATE 35'    -> special handler
  NUMBERED_STREET_DIFF'20TH' vs '21ST' (diff streets)       -> NOT
  LETTERED_DIFF       'AVENUE F' vs 'AVENUE G'              -> NOT
  DIFFERENT_STREET    low overlap                           -> NOT (true-absent)
  OTHER_NEARMISS      leftover near-miss                    -> uncertain

Run from project root:
  python -m scripts.analyze_address_categories
"""

import os
import re
import sys
import time
from collections import defaultdict, Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rapidfuzz import fuzz

from parcel_linkage import normalize_address, STREET_TYPES
from utils.signal_eval import read_parcels, iter_permits, s

THRESHOLD = 88
DIRECTIONALS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW",
                "NORTH", "SOUTH", "EAST", "WEST"}
SUFFIXES = {v.upper() for v in STREET_TYPES.values()} | {"AVENUE", "BOULEVARD",
            "PASS", "POINT", "LANDING", "Bps"}
HIGHWAY = {"IH", "INTERSTATE", "HWY", "HIGHWAY", "US", "FM", "RR", "SVRD",
           "SB", "NB", "EB", "WB", "EXPY", "EXPRESSWAY", "FWY", "FREEWAY",
           "TOLL", "RM", "SH", "LOOP"}
_ORD = re.compile(r"^\d+(ST|ND|RD|TH)$")


def _norm(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def categorize(pname, cname, ratio):
    ps, cs = set(pname.split()), set(cname.split())
    only_p, only_c = ps - cs, cs - ps
    diff = only_p | only_c
    if not diff:
        return "TOKEN_ORDER", True
    if "1/2" in ps or "1/2" in cs:
        return "HALF_ADDRESS", True
    if (ps | cs) & HIGHWAY:
        return "HIGHWAY", None
    if diff <= DIRECTIONALS:
        if (only_p & DIRECTIONALS) and (only_c & DIRECTIONALS):
            return "DIRECTIONAL_CONFLICT", False
        return "DIRECTIONAL_DROP", True
    if diff <= SUFFIXES:
        if (only_p & SUFFIXES) and (only_c & SUFFIXES):
            return "SUFFIX_CONFLICT", False
        return "SUFFIX_MISSING", True
    if "ST" in diff or "SAINT" in diff or "MC" in diff:
        return "SAINT", True
    if any(_ORD.match(t) for t in diff):
        return "NUMBERED_STREET_DIFF", False
    if (only_p and all(len(t) == 1 for t in only_p)) or \
       (only_c and all(len(t) == 1 for t in only_c)):
        return "LETTERED_DIFF", False
    if ratio < 60:
        return "DIFFERENT_STREET", False
    return "OTHER_NEARMISS", None


def main():
    t = time.time()
    print("Indexing parcel address blocks ...")
    parcels = read_parcels(["PropertyAddressFull", "PropertyAddressZIP"])
    by_block = defaultdict(list)
    for rec in parcels.to_dict("records"):
        num, name = _norm(rec.get("PropertyAddressFull"))
        if num:
            by_block[(s(rec.get("PropertyAddressZIP"))[:5], num)].append(name)
    print(f"  {len(by_block):,} blocks ({time.time()-t:.0f}s)")

    cat_count = Counter()
    cat_recoverable = {}
    cat_set_recover = Counter()       # would token_set_ratio>=88 fix it?
    examples = defaultdict(list)
    cache = {}
    n = total_mm = 0
    t = time.time()
    for rec in iter_permits(["Original Address 1", "Original Zip"]):
        n += 1
        num, pname = _norm(rec.get("Original Address 1"))
        zip5 = s(rec.get("Original Zip"))[:5]
        if not num or not zip5:
            continue
        cands = by_block.get((zip5, num))
        if not cands:
            continue
        ck = (zip5, num, pname)
        if ck in cache:
            cat = cache[ck]
            if cat is None:
                continue
        else:
            best_r, best_c = 0, ""
            for c in cands:
                r = fuzz.token_sort_ratio(pname, c)
                if r > best_r:
                    best_r, best_c = r, c
            if best_r >= THRESHOLD:
                cache[ck] = None
                continue
            cat, rec_flag = categorize(pname, best_c, best_r)
            cat_recoverable[cat] = rec_flag
            if fuzz.token_set_ratio(pname.replace("1/2", "").strip(),
                                    best_c) >= THRESHOLD:
                cat_set_recover[cat] += 1
            if len(examples[cat]) < 6:
                examples[cat].append((pname, best_c, round(best_r)))
            cache[ck] = cat
        cat_count[cat] += 1
        total_mm += 1
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t:.0f}s)")

    print(f"\nTotal address mismatches: {total_mm:,}")
    print(f"\n{'CATEGORY':<22}{'COUNT':>10}{'%MM':>7}  REC  SET-FIX  EXAMPLE")
    flagmap = {True: "YES", False: "no ", None: "?? "}
    rec_total = 0
    for cat, c in cat_count.most_common():
        flag = cat_recoverable.get(cat)
        if flag is True:
            rec_total += c
        ex = examples[cat][0] if examples[cat] else ("", "", "")
        print(f"{cat:<22}{c:>10,}{100*c/total_mm:>6.1f}%  {flagmap[flag]}  "
              f"{cat_set_recover[cat]:>6,}  '{ex[0]}' vs '{ex[1]}'")

    print(f"\nSafely recoverable (REC=YES) total: {rec_total:,} "
          f"({100*rec_total/total_mm:.1f}% of mismatches)")
    print(f"token_set_ratio>=88 would fix      : {sum(cat_set_recover.values()):,} "
          f"({100*sum(cat_set_recover.values())/total_mm:.1f}%)")

    print("\nExamples per category:")
    for cat in cat_count:
        print(f"\n[{cat}] (recoverable={flagmap[cat_recoverable.get(cat)]})")
        for p, c, r in examples[cat]:
            print(f"  {r:>3}  '{p}'  ->  '{c}'")


if __name__ == "__main__":
    main()
