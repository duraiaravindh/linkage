"""Signal B (offline) — Geospatial nearest-parcel match."""

from __future__ import annotations

from signals.offline.base import BaseSignal
from utils import assessor
from config.settings import GEO_MATCH_RADIUS_M


class SignalB(BaseSignal):
    signal_id = "B"
    name = "geo"

    def has_required_input(self, loan, prior_results) -> bool:
        return loan.get("latitude") is not None and loan.get("longitude") is not None

    def run(self, loan, prior_results, conversation_history) -> dict:
        hits = assessor.find_by_geo(loan["latitude"], loan["longitude"], GEO_MATCH_RADIUS_M)
        if not hits:
            return self._result("no_match", confidence=0,
                                flags=[f"no parcel within {GEO_MATCH_RADIUS_M:.0f}m"],
                                recommended_next_signal="D")

        nearest = hits[0]["_distance_m"]
        conf = round(95 - (nearest / GEO_MATCH_RADIUS_M) * 45)
        flags = [f"nearest parcel {nearest}m away"]
        if len(hits) > 1:
            flags.append(f"{len(hits)} parcels within radius (ambiguous)")
            conf = min(conf, 70)

        return self._result("completed", confidence=conf, matched_parcels=hits,
                            flags=flags, recommended_next_signal="D")
