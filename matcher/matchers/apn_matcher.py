"""APN exact matcher — highest confidence."""
from collections import defaultdict
from typing import List, Optional

from matcher.matchers.base_matcher import Matcher
from matcher.models import PermitRecord, ParcelRecord, MatchResult
from matcher.normalizers.apn import canonical_apn


class ApnMatcher(Matcher):
    key = "APN"

    def build_index(self, parcels: List[ParcelRecord]) -> None:
        self.by_apn = defaultdict(list)
        for p in parcels:
            k = canonical_apn(p.apn)
            if k:
                self.by_apn[k].append(p)

    def match(self, permit: PermitRecord) -> Optional[MatchResult]:
        k = canonical_apn(permit.apn)
        if not k:
            return None
        hits = self.by_apn.get(k)
        if not hits:
            return None
        if len(hits) > 1:
            return None        # ambiguous base APN -> defer to a later signal
        return MatchResult(permit.permit_id, hits[0].parcel_id, "APN_EXACT",
                           self.confidence, 100.0, f"APN exact {k}")
