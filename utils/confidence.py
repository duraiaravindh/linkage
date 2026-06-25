"""
Confidence aggregation across signals.

Each signal returns a per-signal confidence (0-100). The aggregator combines
them into a single cumulative confidence using a noisy-OR style model: signals
are treated as semi-independent pieces of evidence, so corroborating signals
push confidence up without ever exceeding 100. Signals that agree on the *same*
APN get an extra corroboration boost.
"""

from __future__ import annotations

from config.settings import CONFIDENCE_THRESHOLDS


class ConfidenceAggregator:
    def __init__(self):
        self._cumulative = 0

    def update(self, signal_id: str, result: dict, signal_results: dict) -> int:
        """
        Recompute cumulative confidence from all signal results so far.
        Returns the new cumulative confidence (0-100).
        """
        # Collect per-signal confidences for signals that actually matched.
        confidences = []
        apn_votes = {}
        for sid, res in signal_results.items():
            if not isinstance(res, dict):
                continue
            c = res.get("confidence", 0) or 0
            if c <= 0:
                continue
            confidences.append(c / 100.0)
            for parcel in res.get("matched_parcels", []) or []:
                apn = parcel.get("apn")
                if apn:
                    apn_votes.setdefault(apn, set()).add(sid)

        # Noisy-OR combination: 1 - prod(1 - p_i)
        combined = 1.0
        for p in confidences:
            combined *= (1.0 - p)
        combined = 1.0 - combined

        # Corroboration boost: if >=2 signals voted for the same APN, nudge up.
        max_votes = max((len(v) for v in apn_votes.values()), default=0)
        if max_votes >= 2:
            combined = combined + (1.0 - combined) * 0.25 * (max_votes - 1)

        self._cumulative = min(100, round(combined * 100))
        return self._cumulative

    def get_tier(self, confidence: int) -> str:
        """Map a cumulative confidence to a tier letter (A best ... D worst)."""
        tiers = CONFIDENCE_THRESHOLDS["tiers"]
        for tier in ("A", "B", "C", "D"):
            if confidence >= tiers[tier]:
                return tier
        return "D"
