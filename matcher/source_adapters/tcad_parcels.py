"""Parcel source: TCAD / ATTOM parcel.csv (via utils.signal_eval.read_parcels)."""
from typing import Iterator

from matcher.models import ParcelRecord
from matcher.source_adapters.base_source import BaseParcelSource, pick, to_float
from utils.signal_eval import read_parcels

PARCEL_COLS = [
    "ParcelNumberAlternate", "ParcelNumberRaw",
    "PropertyAddressFull", "PropertyAddressZIP", "PropertyAddressCity",
    "PartyOwner1NameFull",
    "PropertyLatitude", "PropertyLongitude",
    "LegalDescription", "LegalSubdivision", "LegalBlock1", "LegalLotNumber1",
    "LegalSection", "LegalPhase", "LegalUnit",
]


class TcadParcelSource(BaseParcelSource):
    name = "tcad"

    def __init__(self, cols=None, limit=None):
        self.cols = cols or PARCEL_COLS
        self.limit = limit

    def load(self) -> Iterator[ParcelRecord]:
        df = read_parcels(self.cols)
        if self.limit:
            df = df.head(self.limit)
        for r in df.to_dict("records"):
            yield ParcelRecord(
                parcel_id=pick(r, "ParcelNumberAlternate", "ParcelNumberRaw"),
                apn=pick(r, "ParcelNumberAlternate", "ParcelNumberRaw"),
                situs_address=pick(r, "PropertyAddressFull"),
                owner=pick(r, "PartyOwner1NameFull"),
                legal_description=pick(r, "LegalDescription"),
                zip=pick(r, "PropertyAddressZIP")[:5],
                city=pick(r, "PropertyAddressCity"),
                latitude=to_float(pick(r, "PropertyLatitude")),
                longitude=to_float(pick(r, "PropertyLongitude")),
                source_name=self.name,
                raw_record=r,
            )
