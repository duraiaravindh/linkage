"""Legal-description matcher. Blocks on (subdivision_key, lot); fuzzy-resolves
the subdivision; scores with utils.legal.match_legal (block/section guards)."""
from collections import defaultdict
from typing import List, Optional

from rapidfuzz import fuzz, process

from matcher.matchers.base_matcher import Matcher
from matcher.models import PermitRecord, ParcelRecord, MatchResult
from matcher.normalizers.legal import (
    parse_legal, match_legal, components_from_parts,
)

SUBDIV_THRESHOLD = 90    # fuzzy subdivision-key resolution cutoff
LEGAL_THRESHOLD = 85     # minimum match_legal score to accept


class LegalMatcher(Matcher):
    key = "LEGAL"

    def build_index(self, parcels: List[ParcelRecord]) -> None:
        self.by_subdiv = defaultdict(list)        # key -> [(parcel, comp)]
        self.by_kl = defaultdict(list)            # (key, lot) -> [(parcel, comp)]
        for p in parcels:
            r = p.raw_record
            comp = components_from_parts(
                subdivision=str(r.get("LegalSubdivision") or ""),
                block=str(r.get("LegalBlock1") or ""),
                lot=str(r.get("LegalLotNumber1") or ""),
                section=str(r.get("LegalSection") or ""),
                phase=str(r.get("LegalPhase") or ""),
                unit=str(r.get("LegalUnit") or ""))
            k = comp["subdivision_key"]
            if not k:
                continue
            cand = (p, comp)
            self.by_subdiv[k].append(cand)
            for lot in comp["lots"]:
                self.by_kl[(k, lot)].append(cand)
        self._keys = list(self.by_subdiv.keys())
        self._rkey_cache: dict = {}
        self._eval_cache: dict = {}
        self._threshold = self.thresholds.get("legal", LEGAL_THRESHOLD)

    def _resolve_key(self, key):
        if key in self._rkey_cache:
            return self._rkey_cache[key]
        rk = key if key in self.by_subdiv else None
        if rk is None and key:
            hit = process.extractOne(key, self._keys, scorer=fuzz.token_sort_ratio,
                                     score_cutoff=SUBDIV_THRESHOLD)
            rk = hit[0] if hit else None
        self._rkey_cache[key] = rk
        return rk

    def match(self, permit: PermitRecord) -> Optional[MatchResult]:
        legal_text = permit.legal_description
        if not legal_text:
            return None
        cached = self._eval_cache.get(legal_text)
        if cached is None:
            cached = self._evaluate(legal_text)
            self._eval_cache[legal_text] = cached
        parcel_id, score, scenario = cached
        if not parcel_id or score < self._threshold:
            return None
        return MatchResult(permit.permit_id, parcel_id, f"LEGAL_{scenario}",
                           self.confidence, float(score),
                           f"legal {scenario} score {round(score)}")

    def _evaluate(self, legal_text):
        comp = parse_legal(legal_text)
        rk = self._resolve_key(comp["subdivision_key"])
        candidates = []
        if rk:
            if comp["lots"]:
                seen = set()
                for lot in comp["lots"]:
                    for cand in self.by_kl.get((rk, lot), ()):
                        if id(cand) not in seen:
                            seen.add(id(cand))
                            candidates.append(cand)
            else:
                candidates = self.by_subdiv.get(rk, [])
        best_id, best_score, best_scen = "", 0, comp["scenario"]
        for parcel, cand_comp in candidates:
            r = match_legal(comp, cand_comp)
            if r["score"] > best_score:
                best_id, best_score, best_scen = parcel.parcel_id, r["score"], r["scenario"]
        return (best_id, best_score, best_scen)
