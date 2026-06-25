"""
LinkageEngine + final_linkage() entry point.

Confidence-ordered cascade: each matcher only processes permits the previous
matchers left unmatched. Matchers return data; reporting is a separate layer.

CLI:
    python -m matcher.final_linkage --source tabs --county Travis [--limit N]
"""
import argparse
import os
import sys
import time
from typing import List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from matcher.config import Config
from matcher.models import LinkageResult
from matcher.matchers.base_matcher import Matcher
from matcher.matchers.apn_matcher import ApnMatcher
from matcher.matchers.legal_matcher import LegalMatcher
from matcher.matchers.address_matcher import AddressMatcher
from matcher.matchers.geo_matcher import GeoMatcher
from matcher.matchers.owner_matcher import OwnerMatcher

_REGISTRY = {
    "APN": ApnMatcher, "LEGAL": LegalMatcher, "ADDRESS": AddressMatcher,
    "SPATIAL": GeoMatcher, "OWNER": OwnerMatcher,
}


def build_cascade(config: Config) -> List[Matcher]:
    out = []
    for key in config.cascade:
        cls = _REGISTRY[key]
        out.append(cls(confidence=config.confidence.get(key, 100),
                       thresholds=config.thresholds))
    return out


class LinkageEngine:
    def __init__(self, matchers: List[Matcher], config: Config):
        self.matchers, self.config = matchers, config

    def run(self, permit_source, parcel_source, verbose=True) -> LinkageResult:
        t0 = time.time()
        if verbose:
            print("Loading parcels ...")
        parcels = list(parcel_source.load())
        if verbose:
            print(f"  {len(parcels):,} parcels ({time.time()-t0:.0f}s)")
        for m in self.matchers:
            ti = time.time()
            m.build_index(parcels)
            if verbose:
                print(f"  indexed {m.key} ({time.time()-ti:.0f}s)")

        pending = list(permit_source.load())
        if verbose:
            print(f"Loaded {len(pending):,} permits. Running cascade ...")
        result = LinkageResult(matched=[], unmatched=[])
        for m in self.matchers:
            still = []
            hit = 0
            for permit in pending:
                res = m.match(permit)
                if res:
                    result.matched.append(res)
                    hit += 1
                else:
                    still.append(permit)
            if verbose:
                print(f"  {m.key:<8} matched {hit:,}  (remaining {len(still):,})")
            pending = still
        result.unmatched = pending
        if verbose:
            print(f"Done in {time.time()-t0:.0f}s. "
                  f"linked {len(result.matched):,}/{result.total:,}")
        return result


def final_linkage(permit_source, parcel_source, config: Config = None,
                  verbose=True) -> LinkageResult:
    config = config or Config()
    engine = LinkageEngine(build_cascade(config), config)
    return engine.run(permit_source, parcel_source, verbose=verbose)


def _main():
    from matcher.source_adapters.tcad_parcels import TcadParcelSource
    from matcher.source_adapters.tabs import TabsSource
    from matcher.source_adapters.austin import AustinPermitSource
    from matcher.reporting.excel_report import write_report

    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["tabs", "austin"], default="tabs")
    ap.add_argument("--county", default=None)
    ap.add_argument("--city", default=None)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--parcel-limit", type=int, default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if args.source == "tabs":
        psrc = TabsSource(os.path.join("input", "tabs.csv"),
                          county=args.county, city=args.city, limit=args.limit)
    else:
        psrc = AustinPermitSource(limit=args.limit)
    parcels = TcadParcelSource(limit=args.parcel_limit)

    result = final_linkage(psrc, parcels)
    out = args.out or os.path.join("output", f"final_linkage_{args.source}.xlsx")
    write_report(result, out)


if __name__ == "__main__":
    _main()
