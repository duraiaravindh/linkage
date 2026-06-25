"""
Regional normalization profiles.

A profile bundles the region-specific rules (highway/route equivalences, APN
width, etc.) so matchers stay region-agnostic. Select via Config.region.

Today the Texas highway rules live inside utils.address.normalize_highway (and
are applied automatically by clean_address). This module exposes them by region
so a new state can register its own without touching the matchers.
"""
from dataclasses import dataclass
from typing import Callable

from utils.address import normalize_highway as _texas_highway
from utils.apn import APN_BASE_LEN as _TX_APN_LEN


@dataclass(frozen=True)
class RegionProfile:
    name: str
    highway: Callable[[str], str]
    apn_base_len: int


TEXAS = RegionProfile(name="TEXAS", highway=_texas_highway, apn_base_len=_TX_APN_LEN)

# Default fallback: identity highway, generic APN length.
GENERIC = RegionProfile(name="GENERIC", highway=lambda a: a, apn_base_len=_TX_APN_LEN)

_PROFILES = {"TEXAS": TEXAS, "GENERIC": GENERIC}


def get_profile(region: str) -> RegionProfile:
    return _PROFILES.get((region or "TEXAS").upper(), TEXAS)


def register_profile(profile: RegionProfile) -> None:
    _PROFILES[profile.name.upper()] = profile
