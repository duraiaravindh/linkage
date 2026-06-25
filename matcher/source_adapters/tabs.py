"""Permit source: statewide TABS permits (owner_name inside extended_data JSON)."""
import json
from typing import Iterator, Optional

import pandas as pd

from matcher.models import PermitRecord
from matcher.source_adapters.base_source import BasePermitSource, pick, to_float

TABS_COLS = ["permit_number", "address", "city", "county", "state", "zip",
             "latitude", "longitude", "extended_data"]


class TabsSource(BasePermitSource):
    name = "tabs"

    def __init__(self, path, county: Optional[str] = None,
                 city: Optional[str] = None, limit: Optional[int] = None):
        self.path, self.county, self.city, self.limit = path, county, city, limit

    def load(self) -> Iterator[PermitRecord]:
        df = pd.read_csv(self.path, dtype=str,
                         usecols=lambda c: c in TABS_COLS).fillna("")
        if self.county:
            df = df[df["county"].str.upper().str.strip() == self.county.upper()]
        if self.city:
            df = df[df["city"].str.upper().str.strip() == self.city.upper()]
        if self.limit:
            df = df.head(self.limit)
        for r in df.to_dict("records"):
            owner = ""
            try:
                owner = str(json.loads(r.get("extended_data") or "{}")
                            .get("owner_name", "") or "")
            except Exception:
                pass
            yield PermitRecord(
                permit_id=pick(r, "permit_number"),
                address=pick(r, "address"),
                owner=owner,
                zip=pick(r, "zip")[:5],
                city=pick(r, "city"),
                county=pick(r, "county"),
                latitude=to_float(pick(r, "latitude")),
                longitude=to_float(pick(r, "longitude")),
                source_name=self.name,
                raw_record=r,
            )
