"""Match result + overall linkage result."""
from dataclasses import dataclass, field
from typing import List

from .permit import PermitRecord


@dataclass(slots=True)
class MatchResult:
    permit_id: str
    parcel_id: str
    match_method: str        # APN_EXACT, LEGAL_SUBDIVISION_BLOCK_LOT, ADDRESS_*, SPATIAL_*, OWNER_SUPPORTED
    confidence: int          # from config, by method
    score: float             # raw matcher score 0-100
    match_reason: str = ""

    def as_dict(self) -> dict:
        return {
            "permit_id": self.permit_id,
            "parcel_id": self.parcel_id,
            "match_method": self.match_method,
            "confidence": self.confidence,
            "score": round(self.score, 1),
            "match_reason": self.match_reason,
        }


@dataclass
class LinkageResult:
    matched: List[MatchResult] = field(default_factory=list)
    unmatched: List[PermitRecord] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.matched) + len(self.unmatched)

    def by_method(self) -> dict:
        out: dict = {}
        for m in self.matched:
            out[m.match_method] = out.get(m.match_method, 0) + 1
        return out
