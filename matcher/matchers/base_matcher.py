"""Matcher interface. Source-agnostic: PermitRecord/ParcelRecord in, MatchResult out."""
from abc import ABC, abstractmethod
from typing import List, Optional

from matcher.models import PermitRecord, ParcelRecord, MatchResult


class Matcher(ABC):
    #: stable method label / cascade key, e.g. "APN", "ADDRESS"
    key: str = "MATCH"

    def __init__(self, confidence: int = 100, thresholds: Optional[dict] = None):
        self.confidence = confidence
        self.thresholds = thresholds or {}

    @abstractmethod
    def build_index(self, parcels: List[ParcelRecord]) -> None:
        """Build the blocking index ONCE over the full parcel list."""

    @abstractmethod
    def match(self, permit: PermitRecord) -> Optional[MatchResult]:
        """Return a MatchResult, or None if this matcher can't link the permit."""
