"""Signal A (offline) — Address match against the mock assessor."""

from __future__ import annotations

from signals.offline.base import BaseSignal
from parcel_linkage import normalize_address
from utils import assessor


class SignalA(BaseSignal):
    signal_id = "A"
    name = "address"

    def has_required_input(self, loan, prior_results) -> bool:
        return bool(loan.get("property_address"))

    def run(self, loan, prior_results, conversation_history) -> dict:
        norm = normalize_address(
            loan.get("property_address", ""),
            source=loan.get("data_source", ""),
            property_type=loan.get("property_type", ""),
            state_hint=loan.get("state", ""),
        )
        c = norm.components
        flags = [f"normalization: {f}" for f in norm.flags]

        numbers = [c.street_number]
        if norm.is_range_address:
            numbers = [norm.range_start, norm.range_end]

        matched = []
        for num in numbers:
            matched.extend(assessor.find_by_address(num, c.street_name, c.zip, c.city))
        if not matched:
            for num in numbers:
                matched.extend(assessor.find_by_address(num, c.street_name))
            if matched:
                flags.append("matched at county level (no ZIP/city constraint)")

        if not matched:
            return self._result("no_match", confidence=0, flags=flags,
                                normalized_address=norm.normalized_address)

        conf = max(norm.normalization_confidence, 50)
        if c.zip and c.city:
            conf = max(conf, 92)
        if norm.is_range_address:
            conf = min(conf, 70)
            flags.append(f"range address -> {len(matched)} parcels matched")

        return self._result("completed", confidence=conf, matched_parcels=matched,
                            flags=flags, normalized_address=norm.normalized_address,
                            is_range_address=norm.is_range_address,
                            recommended_next_signal="B")
