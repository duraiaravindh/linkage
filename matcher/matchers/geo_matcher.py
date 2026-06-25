"""Spatial matcher: nearest parcel point within N metres (grid-blocked)."""
import math
from collections import defaultdict
from typing import List, Optional

from matcher.matchers.base_matcher import Matcher
from matcher.models import PermitRecord, ParcelRecord, MatchResult

GEO_METERS = 50.0
_CELL = 3          # decimal degrees of rounding for the grid (~111m cells)


def _haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class GeoMatcher(Matcher):
    key = "SPATIAL"

    def build_index(self, parcels: List[ParcelRecord]) -> None:
        self.grid = defaultdict(list)         # (rlat, rlon) -> [(lat, lon, parcel)]
        for p in parcels:
            ll = p.latlon()
            if not ll:
                continue
            lat, lon = ll
            self.grid[(round(lat, _CELL), round(lon, _CELL))].append((lat, lon, p))
        self._max_m = self.thresholds.get("geo_meters", GEO_METERS)

    def match(self, permit: PermitRecord) -> Optional[MatchResult]:
        if permit.latitude is None or permit.longitude is None:
            return None
        lat, lon = permit.latitude, permit.longitude
        rlat, rlon = round(lat, _CELL), round(lon, _CELL)
        step = 10 ** (-_CELL)
        best_d, best = float("inf"), None
        for dlat in (-step, 0, step):
            for dlon in (-step, 0, step):
                cell = (round(rlat + dlat, _CELL), round(rlon + dlon, _CELL))
                for plat, plon, parcel in self.grid.get(cell, ()):
                    d = _haversine_m(lat, lon, plat, plon)
                    if d < best_d:
                        best_d, best = d, parcel
        if not best or best_d > self._max_m:
            return None
        score = max(0.0, 100.0 * (1 - best_d / self._max_m))
        return MatchResult(permit.permit_id, best.parcel_id, "SPATIAL_NEAREST",
                           self.confidence, score, f"{round(best_d, 1)}m away")
