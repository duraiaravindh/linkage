"""
Standalone evaluation of the APN signal ONLY.

Matches permits to parcels on parcel number, with two exact key paths:
  1. 10-digit geo APN:  permit TCAD ID (>=10 digits) -> parcel ParcelNumberAlternate
  2. 6-digit account #:  permit TCAD ID (<10 digits)  -> parcel ParcelNumberRaw

Both are exact (confidence 100). No address/legal/geo, no orchestrator, no
aggregation. Writes output/apn_matches.xlsx.

Run from project root:
  python -m scripts.run_apn_match
"""

import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.apn import canonical_apn
from utils.signal_eval import (read_parcels, iter_permits, write_signal_report,
                               Collector, OUTPUT, s)

PARCEL_APN_COL = "ParcelNumberAlternate"   # 14-digit geo id
PARCEL_ACCT_COL = "ParcelNumberRaw"        # 6-digit account number
PERMIT_ID_COL = "Permit Num"
PERMIT_APN_COL = "TCAD ID"


def main():
    t0 = time.time()

    print("Indexing parcels by canonical APN + account number ...")
    parcels = read_parcels([PARCEL_APN_COL, PARCEL_ACCT_COL])
    by_apn = {}        # canonical 10-digit base -> geo apn
    by_acct = {}       # account digits -> geo apn
    by_acct_int = {}   # int(account) -> geo apn  (leading-zero safe)
    for rec in parcels.to_dict("records"):
        alt = s(rec.get(PARCEL_APN_COL))
        c = canonical_apn(alt)
        if c:
            by_apn.setdefault(c, alt)
        acct = re.sub(r"\D", "", s(rec.get(PARCEL_ACCT_COL)))
        if acct:
            by_acct.setdefault(acct, alt)
            by_acct_int.setdefault(int(acct), alt)
    print(f"  {len(by_apn):,} APNs, {len(by_acct):,} accounts")

    col = Collector()
    n = 0
    n_apn = n_acct = 0
    for rec in iter_permits([PERMIT_ID_COL, PERMIT_APN_COL]):
        n += 1
        pid = s(rec.get(PERMIT_ID_COL))
        papn = s(rec.get(PERMIT_APN_COL))
        digits = re.sub(r"\D", "", papn)

        parcel_apn, method = None, ""
        if len(digits) >= 10:                       # geo-APN path
            parcel_apn = by_apn.get(canonical_apn(papn))
            method = "apn"
        elif digits:                                # account-number path
            parcel_apn = by_acct.get(digits) or by_acct_int.get(int(digits))
            method = "account"

        if parcel_apn:
            if method == "apn":
                n_apn += 1
            else:
                n_acct += 1
            col.add_match({"permit_id": pid, "permit_apn": papn,
                           "parcel_apn": parcel_apn, "match_method": method,
                           "matched": True, "confidence": 100}, score=100)
        else:
            col.add_unmatch({"permit_id": pid, "permit_apn": papn,
                             "parcel_apn": "", "match_method": "",
                             "matched": False, "confidence": 0})
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t0:.0f}s)")

    summary = col.summary(time.time() - t0)
    summary["matched_via_apn"] = n_apn
    summary["matched_via_account"] = n_acct
    print("\nAPN signal:", summary)
    print(f"  via 10-digit APN : {n_apn:,}")
    print(f"  via account #    : {n_acct:,}")
    write_signal_report("APN", os.path.join(OUTPUT, "apn_matches.xlsx"),
                        col.matched, col.unmatched, summary)


if __name__ == "__main__":
    main()
