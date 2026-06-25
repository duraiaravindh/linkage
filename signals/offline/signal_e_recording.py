"""Signal E (offline) — Recording reference match + field extraction."""

from __future__ import annotations

from signals.offline.base import BaseSignal
from utils import assessor


class SignalE(BaseSignal):
    signal_id = "E"
    name = "recording"

    def _ref(self, loan):
        rec = loan.get("recording") or {}
        return {
            "instrument": loan.get("instrument_number") or rec.get("instrument", ""),
            "book": loan.get("book") or rec.get("book", ""),
            "page": loan.get("page") or rec.get("page", ""),
        }

    def has_required_input(self, loan, prior_results) -> bool:
        r = self._ref(loan)
        return bool(r["instrument"] or (r["book"] and r["page"]))

    def run(self, loan, prior_results, conversation_history) -> dict:
        r = self._ref(loan)
        matched = assessor.find_by_recording(instrument=r["instrument"],
                                             book=r["book"], page=r["page"])
        if not matched:
            return self._result("no_match", confidence=0,
                                flags=["no recording match"],
                                recommended_next_signal="F")

        conf = 98 if r["instrument"] else 90
        p = matched[0]
        # Expose extracted_fields so Signals C/D can chain off them.
        extracted = {
            "grantor": p.get("owner", ""),
            "legal_description": p.get("legal", {}),
            "apn_mentioned": p.get("apn", ""),
        }
        return self._result("completed", confidence=conf, matched_parcels=matched,
                            flags=["matched by instrument number" if r["instrument"]
                                   else "matched by book/page"],
                            extracted_fields=extracted,
                            recommended_next_signal="F")
