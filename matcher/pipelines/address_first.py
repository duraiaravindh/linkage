"""
Production address-first permit -> parcel linker.

CORE PRINCIPLE
    Address matching is the primary source of truth. Owner matching NEVER runs
    once a valid address match is found -- it is only a rescue for address
    failures.

FLOW (per permit)
    Stage 1  Address cascade: ZIP+NUM+NAME -> NUM+NAME -> NUM_ONLY
             if score >= threshold  -> ACCEPT, tier=address_matched, STOP.
    Stage 2  Owner rescue (only if address failed):
             token_sort_ratio, >=2 shared tokens, score >= OWNER_THRESHOLD,
             AND the owner must not own > OWNER_MAX_PARCELS parcels
             (else tier=owner_ambiguous).
    Stage 3  address_near_miss (a close-but-below address candidate existed) or
             unmatched.

TIERS: address_matched | owner_rescued | owner_ambiguous | address_near_miss | unmatched

OUTPUT COLUMNS:
    permit_number, permit_address, parcel_address, permit_owner, parcel_owner,
    address_score, address_method, owner_score, decision_stage, match_tier,
    match_reason

CLI:
    python -m matcher.pipelines.address_first --source tabs --county Travis [--limit N]
"""
import argparse
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pandas as pd
from rapidfuzz import fuzz

from matcher.models import ParcelRecord, PermitRecord
from matcher.normalizers.address import norm_address
from matcher.normalizers.owner import clean_owner, safe_owner_score


@dataclass
class AddressFirstConfig:
    address_threshold: int = 88     # ZIP+NUM / NUM+NAME accept score
    num_only_threshold: int = 95    # stricter when only the house number blocks
    near_miss_band: int = 80        # [band, threshold) -> address_near_miss
    owner_threshold: int = 92       # owner rescue accept score (token_sort)
    owner_max_parcels: int = 3      # owner owning more than this -> owner_ambiguous


class AddressFirstLinker:
    def __init__(self, config: AddressFirstConfig = None):
        self.cfg = config or AddressFirstConfig()

    # ---- index ----
    def build(self, parcels: List[ParcelRecord]) -> None:
        self.by_block = defaultdict(list)       # (zip5, num) -> [(name, parcel)]
        self.by_num_name = defaultdict(list)
        self.by_num = defaultdict(list)
        self.by_owner = defaultdict(list)        # first_token -> [(owner_clean, parcel)]
        self.owner_parcels = defaultdict(set)    # owner_clean -> {parcel_id}  (ambiguity)
        for p in parcels:
            num, name, _ = norm_address(p.situs_address)
            if num:
                zip5 = (p.zip or "")[:5]
                entry = (name, p)
                self.by_block[(zip5, num)].append(entry)
                self.by_num_name[(num, name)].append(entry)
                self.by_num[num].append(entry)
            oc = clean_owner(p.owner)
            if len(oc.split()) >= 2:
                self.by_owner[oc.split()[0]].append((oc, p))
                self.owner_parcels[oc].add(p.parcel_id)

    # ---- stage 1: address ----
    @staticmethod
    def _best(p_name, candidates):
        best_score, best = 0, None
        for nm, parcel in candidates:
            sc = max(fuzz.token_sort_ratio(p_name, nm),
                     fuzz.token_set_ratio(p_name, nm))
            if sc > best_score:
                best_score, best = sc, parcel
        return best_score, best

    def _address(self, permit: PermitRecord):
        num, name, _ = norm_address(permit.address)
        if not num or not name:
            return 0, None, ""
        zip5 = (permit.zip or "")[:5]
        bs, bp, method = 0, None, ""
        for key, idx, mname in (((zip5, num), self.by_block, "ZIP+NUM+NAME"),
                                ((num, name), self.by_num_name, "NUM+NAME"),
                                (num, self.by_num, "NUM_ONLY")):
            if bs >= self.cfg.address_threshold:
                break
            sc, parcel = self._best(name, idx.get(key, []))
            if sc > bs:
                bs, bp, method = sc, parcel, mname
        return bs, bp, method

    # ---- stage 2: owner ----
    def _owner(self, permit: PermitRecord):
        oc = clean_owner(permit.owner)
        if len(oc.split()) < 2:
            return 0, None, None
        best_score, best, best_clean = 0, None, None
        for cand_clean, parcel in self.by_owner.get(oc.split()[0], ()):
            sc = safe_owner_score(oc, cand_clean)   # token_sort, >=2 tokens, >=2 shared
            if sc > best_score:
                best_score, best, best_clean = sc, parcel, cand_clean
        return best_score, best, best_clean

    # ---- decision ----
    def link(self, permit: PermitRecord) -> dict:
        _, _, permit_full = norm_address(permit.address)
        row = {
            "permit_number": permit.permit_id,
            "permit_address": permit_full,
            "parcel_address": "",
            "permit_owner": permit.owner,
            "parcel_owner": "",
            "address_score": 0,
            "address_method": "",
            "owner_score": "",          # blank = owner stage NOT run
            "decision_stage": "",
            "match_tier": "",
            "match_reason": "",
        }

        addr_score, parcel, method = self._address(permit)
        row["address_score"] = round(addr_score)
        row["address_method"] = method
        thr = self.cfg.num_only_threshold if method == "NUM_ONLY" else self.cfg.address_threshold

        # STAGE 1 — accept address, STOP (owner never runs)
        if parcel and addr_score >= thr:
            row.update(parcel_address=parcel.situs_address, parcel_owner=parcel.owner,
                       decision_stage="address", match_tier="address_matched",
                       match_reason=f"address {method} score {round(addr_score)} >= {thr}")
            return row

        # STAGE 2 — owner rescue (only because address failed)
        owner_score, owner_parcel, owner_clean = self._owner(permit)
        row["owner_score"] = round(owner_score)
        if owner_parcel and owner_score >= self.cfg.owner_threshold:
            n_parcels = len(self.owner_parcels.get(owner_clean, ()))
            row.update(parcel_address=owner_parcel.situs_address,
                       parcel_owner=owner_parcel.owner, decision_stage="owner")
            if n_parcels > self.cfg.owner_max_parcels:
                row.update(match_tier="owner_ambiguous",
                           match_reason=f"owner score {round(owner_score)} but owner holds "
                                        f"{n_parcels} parcels (> {self.cfg.owner_max_parcels})")
            else:
                row.update(match_tier="owner_rescued",
                           match_reason=f"owner score {round(owner_score)}, owner holds "
                                        f"{n_parcels} parcel(s)")
            return row

        # STAGE 3 — near miss vs unmatched
        if parcel and addr_score >= self.cfg.near_miss_band:
            row.update(parcel_address=parcel.situs_address, parcel_owner=parcel.owner,
                       decision_stage="address", match_tier="address_near_miss",
                       match_reason=f"address {method} score {round(addr_score)} "
                                    f"(< {thr}); owner rescue failed")
        else:
            row.update(decision_stage="none", match_tier="unmatched",
                       match_reason="no address candidate; owner rescue failed")
        return row

    def run(self, permit_source, parcel_source, verbose=True) -> pd.DataFrame:
        t0 = time.time()
        if verbose:
            print("Loading + indexing parcels ...")
        self.build(list(parcel_source.load()))
        if verbose:
            print(f"  indexed ({time.time()-t0:.0f}s). Linking permits ...")
        rows = [self.link(p) for p in permit_source.load()]
        df = pd.DataFrame(rows)
        if verbose:
            print(f"Done in {time.time()-t0:.0f}s")
        return df


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------
def write_report(df: pd.DataFrame, path: str) -> str:
    n = len(df)
    pct = lambda x: round(100 * x / n, 2) if n else 0
    counts = df["match_tier"].value_counts()
    summary = pd.DataFrame(
        [{"tier": t, "count": int(c), "pct": pct(int(c))} for t, c in counts.items()]
        + [{"tier": "TOTAL", "count": n, "pct": 100.0}])
    sheets = {"Summary": summary}
    for tier in ["address_matched", "owner_rescued", "owner_ambiguous",
                 "address_near_miss", "unmatched"]:
        sub = df[df["match_tier"] == tier]
        if not sub.empty:
            sheets[tier] = sub
    for attempt in (path, os.path.splitext(path)[0] + "_new.xlsx"):
        try:
            os.makedirs(os.path.dirname(attempt) or ".", exist_ok=True)
            with pd.ExcelWriter(attempt, engine="openpyxl") as xw:
                for name, d in sheets.items():
                    d.to_excel(xw, sheet_name=name[:31], index=False)
            if attempt != path:
                print(f"  (original locked -> wrote {attempt})")
            print(f"Wrote {attempt}")
            print(summary.to_string(index=False))
            return attempt
        except PermissionError:
            continue
    return path


def _main():
    from matcher.source_adapters.tcad_parcels import TcadParcelSource
    from matcher.source_adapters.tabs import TabsSource
    from matcher.source_adapters.austin import AustinPermitSource

    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["tabs", "austin"], default="tabs")
    ap.add_argument("--county", default=None)
    ap.add_argument("--city", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if args.source == "tabs":
        psrc = TabsSource(os.path.join("input", "tabs.csv"),
                          county=args.county, city=args.city, limit=args.limit)
    else:
        psrc = AustinPermitSource(limit=args.limit)

    df = AddressFirstLinker().run(psrc, TcadParcelSource())
    out = args.out or os.path.join("output", f"address_first_{args.source}.xlsx")
    write_report(df, out)


if __name__ == "__main__":
    _main()
