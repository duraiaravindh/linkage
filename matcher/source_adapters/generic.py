"""
Generic CSV permit source — config-driven, NO code needed for simple sources.

Map your file's columns to the canonical fields with a dict:

    GenericPermitSource("file.csv", colmap={
        "permit_id": "PermitNumber", "address": "SiteAddr",
        "owner": "OwnerName", "zip": "PostalCode"})
"""
from typing import Iterator, Optional

import pandas as pd

from matcher.models import PermitRecord
from matcher.source_adapters.base_source import BasePermitSource, to_float

CANONICAL = ["permit_id", "address", "apn", "owner", "legal_description",
             "zip", "city", "county", "latitude", "longitude"]


class GenericPermitSource(BasePermitSource):
    def __init__(self, path, colmap: dict, name: str = "generic",
                 limit: Optional[int] = None):
        self.path, self.colmap, self.name, self.limit = path, colmap, name, limit

    def _get(self, r, field):
        col = self.colmap.get(field)
        if not col:
            return ""
        v = r.get(col, "")
        return "" if (isinstance(v, float) and v != v) else str(v or "").strip()

    def load(self) -> Iterator[PermitRecord]:
        df = pd.read_csv(self.path, dtype=str).fillna("")
        if self.limit:
            df = df.head(self.limit)
        for r in df.to_dict("records"):
            yield PermitRecord(
                permit_id=self._get(r, "permit_id"),
                address=self._get(r, "address"),
                apn=self._get(r, "apn"),
                owner=self._get(r, "owner"),
                legal_description=self._get(r, "legal_description"),
                zip=self._get(r, "zip")[:5],
                city=self._get(r, "city"),
                county=self._get(r, "county"),
                latitude=to_float(self._get(r, "latitude")),
                longitude=to_float(self._get(r, "longitude")),
                source_name=self.name,
                raw_record=r,
            )
