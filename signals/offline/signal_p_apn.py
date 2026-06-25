"""Signal P (offline) — Parcel-number (APN) match.

The strongest linkage signal: a direct APN match between the source record and
the assessor parcel. Runs first; an exact canonical-APN hit is near-certain.
"""

from __future__ import annotations

from signals.offline.base import BaseSignal
from utils import assessor
from utils.apn import canonical_apn


class SignalP(BaseSignal):
    signal_id = "P"
    name = "parcel_number"

    def has_required_input(self, loan, prior_results) -> bool:
        return bool(loan.get("apn") or loan.get("parcel_number"))

    def run(self, loan, prior_results, conversation_history) -> dict:
        raw = loan.get("apn") or loan.get("parcel_number")
        canon = canonical_apn(raw)
        matched = assessor.find_by_apn(raw)
        if not matched:
            return self._result("no_match", confidence=0,
                                flags=[f"no parcel with APN base {canon or raw}"],
                                recommended_next_signal="A")

        return self._result("completed", confidence=99, matched_parcels=matched,
                            flags=[f"exact APN match (base {canon})"],
                            apn_canonical=canon, recommended_next_signal="A")
