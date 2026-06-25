"""
Standalone evaluation of the LEGAL DESCRIPTION signal ONLY.

Matches permits to parcels purely via utils.legal.parse_legal() +
match_legal() (APN and address ignored entirely). Blocks on subdivision_key
then scores each candidate with the unified legal model.
Writes output/legal_matches.xlsx.

Run from project root:
  python -m scripts.run_legal_match
"""

import os
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rapidfuzz import process, fuzz

from utils.legal import (parse_legal, components_from_parts, match_legal,
                         SUBDIV_THRESHOLD)
from utils.signal_eval import (read_parcels, iter_permits, write_signal_report,
                               Collector, OUTPUT, s)

# matched if legal score >= this. Set high for a PRECISE standalone measurement:
# at 85, lot + subdivision must agree (and block too when both carry one), so a
# different-lot or different-block parcel in the same subdivision is rejected.
# (Lower to ~60 only when other signals corroborate, as in the orchestrator.)
MIN_SCORE = 85

PARCEL_COLS = ["ParcelNumberAlternate", "LegalDescription", "LegalSubdivision",
               "LegalBlock1", "LegalLotNumber1", "LegalSection", "LegalPhase",
               "LegalUnit"]
PERMIT_COLS = ["Permit Num", "Property Legal Description"]


def main():
    t0 = time.time()

    print("Indexing parcels by subdivision key ...")
    parcels = read_parcels(PARCEL_COLS)
    by_subdiv = defaultdict(list)   # key -> [(apn, text, comp)]   (no-lot fallback)
    by_kl = defaultdict(list)       # (key, lot) -> [(apn, text, comp)]   (hot path)
    for rec in parcels.to_dict("records"):
        comp = components_from_parts(
            subdivision=s(rec.get("LegalSubdivision")),
            block=s(rec.get("LegalBlock1")), lot=s(rec.get("LegalLotNumber1")),
            section=s(rec.get("LegalSection")), phase=s(rec.get("LegalPhase")),
            unit=s(rec.get("LegalUnit")))
        key = comp["subdivision_key"]
        if not key:
            continue
        cand = (s(rec.get("ParcelNumberAlternate")), s(rec.get("LegalDescription")), comp)
        by_subdiv[key].append(cand)
        for lot in comp["lots"]:
            by_kl[(key, lot)].append(cand)
    keys = list(by_subdiv.keys())
    print(f"  {len(keys):,} subdivision keys, {len(by_kl):,} (key,lot) buckets")

    # Resolve a permit subdivision key -> the matching parcel key, MEMOIZED so
    # the expensive fuzzy fallback runs at most once per DISTINCT key.
    rkey_cache = {}

    def resolve_key(key):
        if key in rkey_cache:
            return rkey_cache[key]
        rk = key if key in by_subdiv else None
        if rk is None and key:
            hit = process.extractOne(key, keys, scorer=fuzz.token_sort_ratio,
                                     score_cutoff=SUBDIV_THRESHOLD)
            rk = hit[0] if hit else None
        rkey_cache[key] = rk
        return rk

    # The match result depends ONLY on the legal text (the parcel index is
    # fixed), so compute it once per DISTINCT legal string. Permits repeat the
    # same property heavily, so this collapses millions of evaluations.
    eval_cache = {}

    def evaluate(legal_text):
        cached = eval_cache.get(legal_text)
        if cached is not None:
            return cached
        comp = parse_legal(legal_text)
        rk = resolve_key(comp["subdivision_key"])
        # Narrow candidates by (subdivision, lot) — the discriminator — so we
        # only score a handful of parcels, not the whole subdivision. Permits
        # without lots (condo / subdivision-only) fall back to the bucket.
        candidates = []
        if rk:
            if comp["lots"]:
                seen = set()
                for lot in comp["lots"]:
                    for cand in by_kl.get((rk, lot), ()):
                        if id(cand) not in seen:
                            seen.add(id(cand))
                            candidates.append(cand)
            else:
                candidates = by_subdiv.get(rk, [])

        best_score, best_scen, best_legal = 0, comp["scenario"], ""
        for _apn, cand_text, cand_comp in candidates:
            r = match_legal(comp, cand_comp)
            if r["score"] > best_score:
                best_score, best_scen, best_legal = r["score"], r["scenario"], cand_text
        res = (best_score, best_scen, best_legal)
        eval_cache[legal_text] = res
        return res

    col = Collector()
    n = 0
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        pid = s(rec.get("Permit Num"))
        legal_text = s(rec.get("Property Legal Description"))

        best_score, best_scen, best_legal = evaluate(legal_text)

        matched = best_score >= MIN_SCORE
        row = {"permit_id": pid, "permit_legal": legal_text,
               "parcel_legal": best_legal, "legal_score": best_score,
               "scenario": best_scen, "matched": matched}
        if matched:
            col.add_match(row, score=best_score)
        else:
            col.add_unmatch(row)
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t0:.0f}s)")

    summary = col.summary(time.time() - t0)
    print("\nLegal signal:", summary)
    write_signal_report("Legal", os.path.join(OUTPUT, "legal_matches.xlsx"),
                        col.matched, col.unmatched, summary)


if __name__ == "__main__":
    main()
