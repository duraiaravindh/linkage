"""Source adapter base classes + helpers."""
from abc import ABC, abstractmethod
from typing import Iterator, Optional

from matcher.models import PermitRecord, ParcelRecord


def pick(rec: dict, *names: str) -> str:
    """Return the first non-empty value among the given column names (case-tolerant)."""
    low = None
    for n in names:
        if n in rec and rec[n] not in (None, ""):
            v = rec[n]
            return "" if (isinstance(v, float) and v != v) else str(v).strip()
    # case-insensitive fallback
    low = {k.lower(): v for k, v in rec.items()}
    for n in names:
        v = low.get(n.lower())
        if v not in (None, ""):
            return "" if (isinstance(v, float) and v != v) else str(v).strip()
    return ""


def to_float(v) -> Optional[float]:
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


class BasePermitSource(ABC):
    name: str = "permit_source"

    @abstractmethod
    def load(self) -> Iterator[PermitRecord]:
        ...


class BaseParcelSource(ABC):
    name: str = "parcel_source"

    @abstractmethod
    def load(self) -> Iterator[ParcelRecord]:
        ...
