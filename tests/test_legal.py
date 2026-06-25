"""Unit tests for legal-description parsing + scoring (utils.legal)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.legal import parse_legal, match_legal


def _score(a, b):
    return match_legal(parse_legal(a), parse_legal(b))["score"]


# ---- SHOULD match ----
def test_exact_lot_subdiv():
    assert _score("LOT 8 BRIARPATCH", "LOT 8 BRIARPATCH") == 100

def test_reordered_block_lot():
    assert _score("LOT 3 BLK A SOUTH CREEK SEC 1",
                  "SOUTH CREEK SEC 1 BLK A LOT 3") >= 95

def test_section_agree_phase_synonym():
    # SEC 3 vs PHS 3 should be treated as the same section number
    assert _score("LOT 6 BLK G RIVER PLACE SEC 3",
                  "RIVER PLACE PHS 3 BLK G LOT 6") >= 95


# ---- SHOULD NOT match (discriminators) ----
def test_section_guard():
    # same lot+block+subdivision, different SECTION = different parcel
    assert _score("MILWOOD SEC 27A BLK E LOT 17",
                  "MILWOOD SEC 12 BLK E LOT 17") < 85

def test_block_guard():
    assert _score("ESTANCIA HILL COUNTRY PHS 11 BLK F LOT 5",
                  "ESTANCIA HILL COUNTRY PHS 9 BLK E LOT 5") < 85

def test_different_subdivision():
    assert _score("LOT 8 BRIARPATCH", "LOT 8 OAK FOREST") < 85


def _run():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    ok = 0
    for t in tests:
        try:
            t(); print(f"  PASS  {t.__name__}"); ok += 1
        except AssertionError as e:
            print(f"  FAIL  {t.__name__}  {e}")
    print(f"\n{ok}/{len(tests)} passed")
    return ok == len(tests)


if __name__ == "__main__":
    sys.exit(0 if _run() else 1)
