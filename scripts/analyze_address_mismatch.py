"""
Diagnostic: analyze ADDRESS street-name mismatches.

For permits where a parcel exists at the same (ZIP, street-number) but the street
name scored < 88, collect the (permit_name, parcel_name, ratio) pairs and:
  * show the ratio distribution (near-miss vs clearly-different),
  * tally the tokens that differ (directionals? suffixes?),
  * test which alternative scorer / normalization would recover them.

Processes the first 600k permits (enough to find patterns). Read-only.

Run from project root:
  python -m scripts.analyze_address_mismatch
"""

import os
import re
import sys
import time
from collections import defaultdict, Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rapidfuzz import fuzz

from parcel_linkage import normalize_address
from utils.signal_eval import read_parcels, iter_permits, s

THRESHOLD = 88
SAMPLE_PERMITS = 600_000
DIRECTIONALS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW",
                "NORTH", "SOUTH", "EAST", "WEST"}


def _norm(addr):
    n = normalize_address(s(addr), state_hint="TX")
    return n.components.street_number, n.components.street_name.upper()


def _strip_dir(name):
    return " ".join(t for t in name.split() if t not in DIRECTIONALS)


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

    mismatches = []          # (pname, cname, ratio)
    diff_tokens = Counter()
    n = matched = 0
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
        best_r, best_c = 0, ""
        for c in cands:
            r = fuzz.token_sort_ratio(pname, c)
            if r > best_r:
                best_r, best_c = r, c
        if best_r >= THRESHOLD:
            matched += 1
        else:
            mismatches.append((pname, best_c, best_r))
            # tokens present in one name but not the other
            for tok in set(pname.split()) ^ set(best_c.split()):
                diff_tokens[tok] += 1
        if n >= SAMPLE_PERMITS:
            break

    m = len(mismatches)
    print(f"\nProcessed {n:,} permits. Address-mismatch sample: {m:,}")

    # ratio distribution
    buckets = Counter()
    for _, _, r in mismatches:
        buckets[("80-87" if r >= 80 else "70-79" if r >= 70 else
                 "60-69" if r >= 60 else "<60")] += 1
    print("\nRatio distribution of mismatches:")
    for k in ("80-87", "70-79", "60-69", "<60"):
        print(f"  {k:6}: {buckets[k]:>8,} ({round(100*buckets[k]/m,1)}%)")

    # most common differing tokens
    print("\nMost common differing tokens (what's causing the mismatch):")
    for tok, c in diff_tokens.most_common(25):
        tag = " [DIRECTIONAL]" if tok in DIRECTIONALS else ""
        print(f"  {c:>8,}  {tok}{tag}")

    # recovery tests
    set_ok = sum(1 for p, c, _ in mismatches if fuzz.token_set_ratio(p, c) >= THRESHOLD)
    partial_ok = sum(1 for p, c, _ in mismatches if fuzz.partial_ratio(p, c) >= 90)
    dir_ok = sum(1 for p, c, _ in mismatches
                 if fuzz.token_sort_ratio(_strip_dir(p), _strip_dir(c)) >= THRESHOLD)
    both_ok = sum(1 for p, c, _ in mismatches
                  if fuzz.token_set_ratio(_strip_dir(p), _strip_dir(c)) >= THRESHOLD)
    print(f"\nRecovery of the {m:,} mismatches under alternative rules:")
    print(f"  token_set_ratio >= 88            : {set_ok:,} ({round(100*set_ok/m,1)}%)")
    print(f"  partial_ratio >= 90              : {partial_ok:,} ({round(100*partial_ok/m,1)}%)")
    print(f"  strip directionals + token_sort  : {dir_ok:,} ({round(100*dir_ok/m,1)}%)")
    print(f"  strip directionals + token_set   : {both_ok:,} ({round(100*both_ok/m,1)}%)")

    print("\n40 near-miss examples (ratio 70-87, likely recoverable):")
    near = sorted([x for x in mismatches if 70 <= x[2] < 88], key=lambda x: -x[2])
    for p, c, r in near[:40]:
        print(f"  {r:>3}  permit='{p}'   parcel='{c}'")


if __name__ == "__main__":
    main()
