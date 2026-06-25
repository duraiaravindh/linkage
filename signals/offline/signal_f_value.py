"""Signal F (offline) — Value sanity check (final validation)."""

from __future__ import annotations

from signals.offline.base import BaseSignal
from config.settings import VALUE_SANITY_MIN_RATIO, VALUE_SANITY_MAX_RATIO


class SignalF(BaseSignal):
    signal_id = "F"
    name = "value"

    def _value(self, loan):
        return loan.get("subject_value") or loan.get("assessed_value") or loan.get("loan_amount")

    def has_required_input(self, loan, prior_results) -> bool:
        if not self._value(loan):
            return False
        return any(
            isinstance(r, dict) and r.get("matched_parcels")
            for r in prior_results.values()
        )

    def run(self, loan, prior_results, conversation_history) -> dict:
        loan_amt = float(self._value(loan))

        seen, total = set(), 0
        for r in prior_results.values():
            if not isinstance(r, dict):
                continue
            for p in r.get("matched_parcels", []) or []:
                apn = p.get("apn")
                if apn and apn not in seen:
                    seen.add(apn)
                    total += p.get("assessed_value", 0) or 0

        if total <= 0:
            return self._result("no_match", confidence=0,
                                flags=["no assessed value available to validate"],
                                recommended_next_signal="DONE")

        ratio = loan_amt / total
        flags = [f"loan-to-assessed ratio {ratio:.2f} "
                 f"(loan {loan_amt:,.0f} / assessed {total:,.0f})"]

        if ratio < VALUE_SANITY_MIN_RATIO or ratio > VALUE_SANITY_MAX_RATIO:
            flags.append("VALUE_OUT_OF_BAND: loan amount inconsistent with matched parcel(s)")
            return self._result("completed", confidence=20, flags=flags,
                                disposition="review", recommended_next_signal="DONE")

        return self._result("completed", confidence=60, flags=flags,
                            disposition="confirm", recommended_next_signal="DONE")
