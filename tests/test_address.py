"""
Unit tests for utils.address — the canonical normalization rules.

Runs with pytest OR standalone:
    python -m pytest tests/test_address.py -q
    python tests/test_address.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rapidfuzz import fuzz

from utils.address import (
    clean_owner, safe_owner_score, norm_address, clean_address,
)


def _name(a):
    return norm_address(a)[1]


def _score(a, b):
    pa, pb = _name(a), _name(b)
    return max(fuzz.token_sort_ratio(pa, pb), fuzz.token_set_ratio(pa, pb))


def _own(a, b):
    return safe_owner_score(clean_owner(a), clean_owner(b))


# ---- address: SHOULD match (recoveries we built) ----
def test_saint_equivalence():
    assert _score("1513 W ST JOHNS AVE", "1513 WEST SAINT JOHNS AVE") >= 88

def test_mc_prefix():
    assert _score("5000 MC CALL RD", "5000 MCCALL ROAD") >= 88

def test_missing_suffix():
    assert _score("808 GLEN ALLEN", "808 GLEN ALLEN STREET") >= 88

def test_interstate():
    assert _score("9600 I-35 SOUTH", "9600 INTERSTATE 35 SOUTH") >= 88

def test_fm_equals_ranch_road():
    assert _score("7301 NORTH FM 620", "7301 NORTH RANCH ROAD 620") >= 88

def test_mopac_spacing():
    assert _score("8303 N MOPAC EXPRESSWAY", "8303 N MO PAC EXPRESSWAY") >= 88

def test_centre_center():
    assert _score("8001 CENTER PARK DR", "8001 CENTRE PARK DRIVE") >= 88

def test_capital_of_texas():
    assert _score("912 S CAPITAL OF TX HWY", "912 S CAPITAL OF TEXAS HIGHWAY") >= 88


# ---- address: SHOULD NOT match (precision guards) ----
def test_reject_different_street():
    assert _score("5816 TAUNTE DR", "5816 MIRAMONTE DRIVE") < 88

def test_reject_numbered_street():
    assert _score("1905 EAST 21ST ST", "1905 WEST 41ST STREET") < 88

def test_reject_highway_direction():
    # same route number, opposite direction = different segment/parcel
    assert _score("119 RANCH ROAD 620 SOUTH", "119 RANCH ROAD 620 NORTH") < 88


# ---- empty-name guard: highway addresses must not normalize to "" ----
def test_highway_name_not_empty():
    assert _name("119 RANCH ROAD 620 SOUTH") != ""
    assert _name("7301 NORTH FM 620") != ""


# ---- owner: subset false positives must be rejected ----
def test_owner_reject_single_token():
    assert _own("ROBERT PALMER", "ROBERT") == 0
    assert _own("MARIA GARCIA", "GARCIA") == 0

def test_owner_reject_entity_collapse():
    # 'FLOYD FAMILY TRUST' should not rescue 'FARON FLOYD' on a shared surname
    assert _own("FARON FLOYD", "FLOYD FAMILY TRUST") == 0

def test_owner_accept_full_name_reordered():
    assert _own("JOHN A SMITH", "SMITH JOHN A") >= 90

def test_owner_reject_one_shared_token():
    # share only 'AUSTIN' -> not enough evidence
    assert _own("AUSTIN PROPERTIES", "AUSTIN HOMES") == 0


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {t.__name__}  {e}")
    print(f"\n{passed}/{len(tests)} passed")
    return passed == len(tests)


if __name__ == "__main__":
    sys.exit(0 if _run() else 1)
