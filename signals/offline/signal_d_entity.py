"""Signal D (offline) — Entity / owner fuzzy match."""

from __future__ import annotations

from signals.offline.base import BaseSignal
from utils import assessor
from config.settings import ENTITY_NAME_MIN_RATIO


class SignalD(BaseSignal):
    signal_id = "D"
    name = "entity"

    def _name(self, loan, prior_results):
        return (loan.get("owner_name") or loan.get("borrower_name") or loan.get("grantor_name")
                or prior_results.get("E", {}).get("extracted_fields", {}).get("grantor")
                or "")

    def has_required_input(self, loan, prior_results) -> bool:
        return bool(self._name(loan, prior_results))

    def run(self, loan, prior_results, conversation_history) -> dict:
        name = self._name(loan, prior_results)
        matched = assessor.find_by_owner(name, ENTITY_NAME_MIN_RATIO)
        if not matched:
            return self._result("no_match", confidence=0,
                                flags=[f"no owner match for '{name}'"],
                                recommended_next_signal="C")

        best = matched[0]["_name_ratio"]
        conf = round(best * 100)
        flags = [f"best owner ratio {best} ('{matched[0]['owner']}')"]
        if len(matched) > 1:
            conf = min(conf, 60)
            flags.append(f"owner holds {len(matched)} parcels (not discriminating alone)")

        return self._result("completed", confidence=conf, matched_parcels=matched,
                            flags=flags, normalized_name=name.upper(),
                            recommended_next_signal="C")
