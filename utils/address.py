"""
Canonical address + owner normalization for permit <-> parcel matching.

SINGLE SOURCE OF TRUTH. Import these everywhere instead of re-defining
clean_address / normalize_highway / clean_owner / safe_owner_score in each
script (which is how they drifted before). Covered by tests/test_address.py.

Public API
----------
clean_address(addr)            -> cleaned upper-case street string
normalize_highway(addr)        -> highway/route canonicalization (used by clean_address)
norm_address(addr)             -> (street_number, street_name, normalized_full)
clean_owner(name)              -> owner string stripped of entity noise/punctuation
safe_owner_score(a, b)         -> conservative person-name score (0 unless strong)
"""

import re

from rapidfuzz import fuzz

from parcel_linkage import normalize_address

__all__ = ["clean_address", "normalize_highway", "norm_address",
           "clean_owner", "safe_owner_score"]

# --------------------------------------------------------------------------
# regexes
# --------------------------------------------------------------------------
UNIT_RE = re.compile(
    r'\b(?:UNIT|APT|APARTMENT|STE|SUITE|ROOM|RM|BLDG|BUILDING)\s+\w+\b', re.I)
DIR_RE = re.compile(r'\b(?:NB|SB|EB|WB)\b', re.I)
# Entity / suffix noise stripped before owner name comparison.
OWNER_NOISE_RE = re.compile(
    r'\b(?:LLC|INC|CORP|LTD|LP|LLP|CO|COMPANY|JR|SR|II|III|IV|REV)\b', re.I)


def _s(x):
    return "" if x is None else str(x)


# --------------------------------------------------------------------------
# address
# --------------------------------------------------------------------------
def normalize_highway(a):
    """Canonicalize Texas highway/route forms so equivalents compare equal."""
    # MoPac spacing: 'MO PAC' -> 'MOPAC'
    a = re.sub(r"\bMO\s+PAC\b", "MOPAC", a)
    # Interstate: I35, I-35, IH 35, INTERSTATE 35 -> INTERSTATE 35
    a = re.sub(r"\bI[\s-]?H?[\s-]?(\d+)\b", r"INTERSTATE \1", a)
    a = re.sub(r"\bINTERSTATE\s+HIGHWAY\s+(\d+)\b", r"INTERSTATE \1", a)
    # Farm/Ranch roads are interchangeable BY NUMBER in Travis:
    # FM / RM / RR / RANCH ROAD / RANCH TO MARKET / 'FM RR' -> RM <num>
    a = re.sub(r"\bF\s*M\s+(?:RR\s+)?(\d+)(?:\s+ROAD)?\b", r"RM \1", a)
    a = re.sub(r"\b(?:RANCH\s+ROAD|RANCH\s+TO\s+MARKET|R\s+R|RR|R\s*M|RM)\s+(\d+)\b", r"RM \1", a)
    # US / State highway
    a = re.sub(r"\bUS\s+(?:HIGHWAY|HWY)\s+(\d+)\b", r"US \1", a)
    a = re.sub(r"\b(?:STATE\s+HIGHWAY|STATE\s+HWY|S\s*H|HIGHWAY|HWY)\s+(\d+)\b",
               r"STATE HIGHWAY \1", a)
    return a


def clean_address(addr):
    """Upper-case, strip unit/dir/half noise, canonicalize Saint/Mc/highway."""
    addr = _s(addr).upper().replace(",", " ")     # 'RANCH ROAD, 620' -> 'RANCH ROAD 620'
    addr = UNIT_RE.sub("", addr)
    addr = DIR_RE.sub("", addr)
    addr = re.sub(r"\b1/2\b|\bHALF\b", "", addr)
    addr = re.sub(r"\bSVRD\b", "SERVICE ROAD", addr)
    addr = re.sub(r"\bSAINT\b", "ST", addr)       # 'ST JOHNS' == 'SAINT JOHNS' after norm
    addr = re.sub(r"\bMC\s+([A-Z])", r"MC\1", addr)   # 'MC CALL' -> 'MCCALL'
    addr = re.sub(r"\bCENTRE\b", "CENTER", addr)  # CENTRE <-> CENTER
    addr = re.sub(r"\bOF TX\b", "OF TEXAS", addr)  # 'Capital of TX Hwy' -> Texas
    addr = normalize_highway(addr)
    return re.sub(r"\s+", " ", addr).strip()


def norm_address(addr):
    """Return (street_number, street_name, normalized_full) for an address.

    Falls back to the cleaned remainder after the leading number when
    normalize_address loses the name on highway/route addresses (e.g.
    'RM 620 NORTH') -- this preserves directionals AND prevents empty names
    that would otherwise false-match other empty names at 100.
    """
    cleaned = clean_address(addr)
    n = normalize_address(_s(cleaned), state_hint="TX")
    num = n.components.street_number
    name = n.components.street_name.upper()
    if num and not name:
        rest = re.sub(r"^\s*" + re.escape(num) + r"\b", "", cleaned).strip()
        rest = re.sub(r"\b\d{5}(?:-\d{4})?\b", "", rest)
        rest = re.sub(r"\b(?:TX|TEXAS)\b", "", rest).strip()
        name = rest.upper()
    return num, name, n.normalized_address.upper()


# --------------------------------------------------------------------------
# owner
# --------------------------------------------------------------------------
def clean_owner(name):
    """Strip legal-entity suffixes and punctuation for owner-name comparison."""
    name = OWNER_NOISE_RE.sub("", _s(name).upper())
    name = re.sub(r"[,.]", " ", name)
    return re.sub(r"\s+", " ", name).strip()


def safe_owner_score(a_clean, b_clean):
    """Conservative person-name match. 0 unless strong evidence.

    Both inputs must already be clean_owner()'d. Returns 0 unless BOTH sides
    have >=2 tokens (a real full name) AND share >=2 tokens -- this rejects the
    token_set subset inflation (e.g. 'ROBERT PALMER' vs 'ROBERT' -> 0).
    Uses token_sort_ratio ONLY (never token_set).
    """
    a, b = a_clean.split(), b_clean.split()
    if len(a) < 2 or len(b) < 2:
        return 0
    if len(set(a) & set(b)) < 2:
        return 0
    return int(fuzz.token_sort_ratio(a_clean, b_clean))
