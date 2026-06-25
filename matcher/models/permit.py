"""Canonical permit record — every permit source maps into this shape."""
from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True)
class PermitRecord:
    permit_id: str
    address: str = ""
    apn: str = ""
    owner: str = ""
    legal_description: str = ""
    zip: str = ""
    city: str = ""
    county: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    source_name: str = ""
    raw_record: dict = field(default_factory=dict)   # provenance; never matched on
