"""
Real-data demo: link the Austin permit sample to the Travis County parcel
(from data/sample_austin.py). Shows the per-record signal pipeline end to end.

Run from project root:
  python -m scripts.link_permits
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from utils import assessor
from utils.parsers import parse_parcel, parse_permit
from data.sample_austin import PARCEL_TOKENS, PERMIT_TOKENS
from orchestrator import ParcelLinkageAgent

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


def main():
    assessor.reset_parcels()
    parcel = parse_parcel(PARCEL_TOKENS)
    assessor.register_parcel(parcel)
    print("Loaded parcel:")
    print(f"  APN        : {parcel['apn']}  (canonical {parcel['apn_canonical']})")
    print(f"  Address    : {parcel['address']}")
    print(f"  Legal      : {parcel['legal_text']}  -> {parcel['legal']}")
    print(f"  Coords     : {parcel['lat']}, {parcel['lon']}")
    print(f"  Owner      : {parcel['owner']}")
    print(f"  Assessed   : {parcel['assessed_value']:,}\n")

    records = [parse_permit(tok) for tok in PERMIT_TOKENS]
    agent = ParcelLinkageAgent()
    results = agent.run_batch(records)

    print("\n================ PERMIT -> PARCEL LINKAGE ================")
    for rec, res in zip(records, results):
        print(f"\n{rec['record_id']}  ({rec['source']})")
        print(f"  provided : {res['provided_details']}")
        print(f"  signals  : {res['signals_run']}")
        print(f"  -> linked parcel: {res['linked_parcel_apn']} "
              f"(count={res['parcel_count']}, confidence={res['confidence_score']}, "
              f"tier {res['tier']})")


if __name__ == "__main__":
    main()
