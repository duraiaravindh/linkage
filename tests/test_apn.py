"""Unit tests for APN normalization (utils.apn.canonical_apn)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.apn import canonical_apn


def test_strip_suffix():
    assert canonical_apn("01433602060000") == "0143360206"

def test_dashes():
    assert canonical_apn("0143-3602-06") == "0143360206"

def test_already_base():
    assert canonical_apn("0143360206") == "0143360206"

def test_blank_and_none():
    assert canonical_apn("") == ""
    assert canonical_apn(None) == ""

def test_nondigit():
    assert canonical_apn("N/A") == ""

def test_nan_float():
    assert canonical_apn(float("nan")) == ""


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
