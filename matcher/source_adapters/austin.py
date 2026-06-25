"""Permit source: Austin / TCAD permits via utils.signal_eval.iter_permits.

Defensive column mapping — the permit extract carries several naming styles
(`Permit Num` / `permit_number`, `Latitude` / `latitude`, etc.).
"""
from typing import Iterator, Optional

from matcher.models import PermitRecord
from matcher.source_adapters.base_source import BasePermitSource, pick, to_float
from utils.signal_eval import iter_permits

# Union of every column any field might appear under.
PERMIT_COLS = ["Permit Num", "permit_number", "address", "Original Address 1",
               "zip", "Original Zip", "Property Legal Description",
               "Latitude", "Longitude", "extended_data", "owner_name"]


class AustinPermitSource(BasePermitSource):
    name = "austin"

    def __init__(self, cols=None, limit: Optional[int] = None):
        self.cols = cols or PERMIT_COLS
        self.limit = limit

    def load(self) -> Iterator[PermitRecord]:
        n = 0
        for r in iter_permits(self.cols):
            yield PermitRecord(
                permit_id=pick(r, "Permit Num", "permit_number"),
                address=pick(r, "address", "Original Address 1"),
                legal_description=pick(r, "Property Legal Description"),
                owner=pick(r, "owner_name"),
                zip=pick(r, "zip", "Original Zip")[:5],
                latitude=to_float(pick(r, "Latitude", "latitude")),
                longitude=to_float(pick(r, "Longitude", "longitude")),
                source_name=self.name,
                raw_record=r,
            )
            n += 1
            if self.limit and n >= self.limit:
                break
