"""Address cascade matcher: ZIP+NUM -> NUM+NAME -> NUM_ONLY (highway-normalized)."""
from collections import defaultdict
from typing import List, Optional

from rapidfuzz import fuzz

from matcher.matchers.base_matcher import Matcher
from matcher.models import PermitRecord, ParcelRecord, MatchResult
from matcher.normalizers.address import norm_address

NAME_THRESHOLD = 88
NUM_ONLY_THRESHOLD = 95


class AddressMatcher(Matcher):
    key = "ADDRESS"

    def build_index(self, parcels: List[ParcelRecord]) -> None:
        self.by_block = defaultdict(list)      # (zip5, num) -> [(name, parcel)]
        self.by_num_name = defaultdict(list)   # (num, name) -> [...]
        self.by_num = defaultdict(list)        # num -> [...]
        for p in parcels:
            num, name, _ = norm_address(p.situs_address)
            if not num:
                continue
            zip5 = (p.zip or "")[:5]
            entry = (name, p)
            self.by_block[(zip5, num)].append(entry)
            self.by_num_name[(num, name)].append(entry)
            self.by_num[num].append(entry)
        self._name_thr = self.thresholds.get("address_name", NAME_THRESHOLD)
        self._num_thr = self.thresholds.get("address_num_only", NUM_ONLY_THRESHOLD)

    @staticmethod
    def _best(p_name, candidates):
        best_score, best = 0, None
        for nm, parcel in candidates:
            sc = max(fuzz.token_sort_ratio(p_name, nm),
                     fuzz.token_set_ratio(p_name, nm))
            if sc > best_score:
                best_score, best = sc, parcel
        return best_score, best

    def match(self, permit: PermitRecord) -> Optional[MatchResult]:
        p_num, p_name, _ = norm_address(permit.address)
        if not p_num or not p_name:
            return None
        zip5 = (permit.zip or "")[:5]
        bs, bp, method = 0, None, ""
        for key, idx, mname in (((zip5, p_num), self.by_block, "ADDRESS_EXACT"),
                                ((p_num, p_name), self.by_num_name, "ADDRESS_NUM_NAME"),
                                (p_num, self.by_num, "ADDRESS_NUM_ONLY")):
            if bs >= self._name_thr:
                break
            sc, parcel = self._best(p_name, idx.get(key, []))
            if sc > bs:
                bs, bp, method = sc, parcel, mname
        thr = self._num_thr if method == "ADDRESS_NUM_ONLY" else self._name_thr
        if not bp or bs < thr:
            return None
        return MatchResult(permit.permit_id, bp.parcel_id, method,
                           self.confidence, float(bs),
                           f"address via {method} score {round(bs)}")
