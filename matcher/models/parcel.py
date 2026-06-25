"""Canonical parcel record — every parcel source maps into this shape."""
from dataclasses import dataclass, field
from typing import Optional, Tuple


@dataclass(slots=True)
class ParcelRecord:
    parcel_id: str
    apn: str = ""
    situs_address: str = ""
    owner: str = ""
    legal_description: str = ""
    zip: str = ""
    city: str = ""
    # geometry: shapely geom OR (lat, lon) point. The geo matcher handles both.
    geometry: object = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    source_name: str = ""
    raw_record: dict = field(default_factory=dict)   # structured legal fields live here

    def latlon(self) -> Optional[Tuple[float, float]]:
        if self.latitude is not None and self.longitude is not None:
            return (self.latitude, self.longitude)
        if isinstance(self.geometry, (tuple, list)) and len(self.geometry) == 2:
            return tuple(self.geometry)
        return None
