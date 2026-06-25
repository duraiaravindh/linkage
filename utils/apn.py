"""
APN (Assessor Parcel Number) normalization.

The assessor extract carries the full APN with a sub-parcel suffix
(e.g. "01433602060000"), while permits carry the 10-digit base
("0143360206"). To join them we reduce both to a canonical base:

    strip everything but digits, then if longer than 10 digits take the
    first 10 (the Travis County geo-id base; the trailing digits are a
    sub-account / unit suffix).

    "01433602060000" -> "0143360206"
    "0143360206"     -> "0143360206"
    "0143-3602-06"   -> "0143360206"

NOTE: this 10-digit rule fits the Travis County (TX) sample. Other
counties use different APN widths; expose APN_BASE_LEN per county if you
extend this beyond Travis.
"""

from __future__ import annotations

import re

APN_BASE_LEN = 10


def canonical_apn(raw: str) -> str:
    if raw is None or isinstance(raw, float):   # handles NaN / None from pandas
        return ""
    digits = re.sub(r"\D", "", str(raw))
    if not digits:
        return ""
    if len(digits) > APN_BASE_LEN:
        return digits[:APN_BASE_LEN]
    return digits
