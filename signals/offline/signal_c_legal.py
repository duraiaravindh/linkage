"""Signal C (offline) — Legal description matching.

Fully unified through utils.legal: the record's legal text is parsed into
canonical components and matched against parcels via the assessor's subdivision
index + normalized scorer. No raw-string lookups; the confidence IS the legal
match score (0-100), so it's directly explainable.
"""

from __future__ import annotations

from signals.offline.base import BaseSignal
from utils import assessor
from utils import legal

# Minimum legal score to treat a candidate as a match.
MIN_SCORE = 60


class SignalC(BaseSignal):
    signal_id = "C"
    name = "legal"

    def _components(self, loan, prior_results):
        raw = loan.get("legal_description")
        if isinstance(raw, dict):
            return legal.components_from_legal_dict(raw)
        if raw:
            return legal.parse_legal(str(raw))
        chained = prior_results.get("E", {}).get("extracted_fields", {}).get("legal_description")
        if isinstance(chained, dict):
            return legal.components_from_legal_dict(chained)
        return legal.parse_legal(str(chained)) if chained else legal.parse_legal("")

    def has_required_input(self, loan, prior_results) -> bool:
        comp = self._components(loan, prior_results)
        return bool(comp["lots"] or comp["unit"] or comp["abstract"] or comp["subdivision_key"])

    def run(self, loan, prior_results, conversation_history) -> dict:
        comp = self._components(loan, prior_results)
        lot = ",".join(sorted(comp["lots"])) or "-"
        flags = [f"scenario={comp['scenario']} lot={lot} "
                 f"block={comp['block'] or '-'} sub={comp['subdivision_key'] or '-'}"]
        if comp["multi"]:
            flags.append("multi-parcel indicator present in legal description")

        matched = assessor.find_by_legal_components(comp, min_score=MIN_SCORE)
        if not matched:
            return self._result("no_match", confidence=0, flags=flags,
                                recommended_next_signal="E")

        # Confidence = best legal match score (already 0-100 and explainable).
        best = matched[0]["_legal_score"]
        flags.append(f"legal score={best} ({matched[0]['_legal_scenario']}) "
                     f"matched={matched[0]['_legal_matched']}")
        if len(matched) > 1:
            flags.append(f"{len(matched)} parcels above threshold")

        return self._result("completed", confidence=best, matched_parcels=matched,
                            flags=flags, is_multi_parcel=comp["multi"],
                            recommended_next_signal="E")
