"""Owner-assisted matcher (lowest confidence). Uses the SAFE owner scorer."""
from collections import defaultdict
from typing import List, Optional

from matcher.matchers.base_matcher import Matcher
from matcher.models import PermitRecord, ParcelRecord, MatchResult
from matcher.normalizers.owner import clean_owner, safe_owner_score

OWNER_THRESHOLD = 90


class OwnerMatcher(Matcher):
    key = "OWNER"

    def build_index(self, parcels: List[ParcelRecord]) -> None:
        self.by_owner = defaultdict(list)     # first_token -> [(clean, parcel)]
        for p in parcels:
            oc = clean_owner(p.owner)
            if len(oc.split()) >= 2:
                self.by_owner[oc.split()[0]].append((oc, p))
        self._thr = self.thresholds.get("owner", OWNER_THRESHOLD)

    def match(self, permit: PermitRecord) -> Optional[MatchResult]:
        oc = clean_owner(permit.owner)
        toks = oc.split()
        if len(toks) < 2:
            return None
        best_score, best = 0, None
        for cclean, parcel in self.by_owner.get(toks[0], ()):
            sc = safe_owner_score(oc, cclean)
            if sc > best_score:
                best_score, best = sc, parcel
        if not best or best_score < self._thr:
            return None
        return MatchResult(permit.permit_id, best.parcel_id, "OWNER_SUPPORTED",
                           self.confidence, float(best_score),
                           f"owner-name match score {best_score}")
