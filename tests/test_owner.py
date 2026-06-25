"""Unit tests for owner normalization + safe scoring (utils.address)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.address import clean_owner, safe_owner_score


def _own(a, b):
    return safe_owner_score(clean_owner(a), clean_owner(b))


def test_clean_strips_entity():
    assert clean_owner("AUSTIN PROPERTIES LLC") == "AUSTIN PROPERTIES"
    assert clean_owner("SMITH, JOHN A") == "SMITH JOHN A"

def test_reject_subset_single_token():
    assert _own("ROBERT PALMER", "ROBERT") == 0
    assert _own("MARIA GARCIA", "GARCIA") == 0

def test_reject_entity_collapse():
    assert _own("FARON FLOYD", "FLOYD FAMILY TRUST") == 0

def test_reject_one_shared_token():
    assert _own("AUSTIN PROPERTIES", "AUSTIN HOMES") == 0

def test_accept_full_name_reordered():
    assert _own("JOHN A SMITH", "SMITH JOHN A") >= 90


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
