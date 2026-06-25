"""
Run a SINGLE signal in isolation against one record — for inspecting how each
matcher behaves on its own (the orchestrator otherwise stops early on auto-accept).

Loads the Travis parcel sample into the assessor, then runs the chosen signal on
one Austin permit record and prints that signal's raw result.

Run from project root:
  python -m scripts.run_signal --signal P          # parcel-number (APN)
  python -m scripts.run_signal --signal A          # address
  python -m scripts.run_signal --signal B          # coordinates / geo
  python -m scripts.run_signal --signal C          # legal description
  python -m scripts.run_signal --signal D          # owner / entity
  python -m scripts.run_signal --signal E          # recording reference
  python -m scripts.run_signal --signal F          # value sanity check
  python -m scripts.run_signal --all               # run every signal, one by one
  python -m scripts.run_signal --signal A --permit-index 1
  python -m scripts.run_signal --signal C --record '{"legal_description":"LOT 6 BLK G RIVER PLACE SEC 3"}'
"""

import os
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import assessor
from utils.parsers import parse_parcel, parse_permit
from data.sample_austin import PARCEL_TOKENS, PERMIT_TOKENS
from orchestrator import _load_signal_classes

SIGNAL_ORDER = ["P", "A", "B", "D", "C", "E", "F"]
LABELS = {"P": "parcel-number (APN)", "A": "address", "B": "geo/coordinates",
          "C": "legal description", "D": "owner/entity", "E": "recording", "F": "value"}


def load_parcel():
    assessor.reset_parcels()
    assessor.register_parcel(parse_parcel(PARCEL_TOKENS))


def get_record(args):
    if args.record:
        return json.loads(args.record)
    return parse_permit(PERMIT_TOKENS[args.permit_index])


def run_one(sid, signals, record, prior_results):
    sig = signals[sid]
    print(f"\n=== Signal {sid}  ({LABELS[sid]}) ===")
    if not sig.has_required_input(record, prior_results):
        print("  SKIPPED - record does not carry the detail this signal needs")
        return {"status": "skipped"}
    res = sig.run(loan=record, prior_results=prior_results, conversation_history=[])
    print(f"  status     : {res.get('status')}")
    print(f"  confidence : {res.get('confidence')}")
    print(f"  matched    : {[p.get('apn') for p in res.get('matched_parcels', [])]}")
    print(f"  flags      : {res.get('flags')}")
    return res


def main():
    ap = argparse.ArgumentParser(description="Run one signal in isolation")
    ap.add_argument("--signal", choices=SIGNAL_ORDER, help="which signal to run")
    ap.add_argument("--all", action="store_true", help="run each signal one by one")
    ap.add_argument("--permit-index", type=int, default=0,
                    help="which sample permit (0-4) to use as the record")
    ap.add_argument("--record", help="JSON record to use instead of the sample permit")
    ap.add_argument("--chain", action="store_true",
                    help="feed each signal's result forward (so C/D/E/F see prior context)")
    args = ap.parse_args()

    load_parcel()
    signals = {sid: cls(None) for sid, cls in _load_signal_classes().items()}
    record = get_record(args)
    print(f"Record: {record.get('record_id', '(custom)')}  "
          f"details={[k for k,v in record.items() if v]}")

    prior = {}
    if args.all:
        for sid in SIGNAL_ORDER:
            res = run_one(sid, signals, record, prior)
            if args.chain:
                prior[sid] = res
    elif args.signal:
        run_one(args.signal, signals, record, prior)
    else:
        ap.error("pass --signal <X> or --all")


if __name__ == "__main__":
    main()
