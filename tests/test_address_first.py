"""Decision-rule tests for the address-first pipeline (synthetic, no data files)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from matcher.models import ParcelRecord, PermitRecord
from matcher.pipelines.address_first import AddressFirstLinker


def _linker():
    parcels = [
        ParcelRecord(parcel_id="P1", situs_address="100 OAK ST", zip="78701", owner="JOHN A SMITH"),
        ParcelRecord(parcel_id="P2", situs_address="200 ELM ST", zip="78702", owner="CITY OF AUSTIN"),
        ParcelRecord(parcel_id="P3", situs_address="201 ELM ST", zip="78702", owner="CITY OF AUSTIN"),
        ParcelRecord(parcel_id="P4", situs_address="202 ELM ST", zip="78702", owner="CITY OF AUSTIN"),
        ParcelRecord(parcel_id="P5", situs_address="203 ELM ST", zip="78702", owner="CITY OF AUSTIN"),
    ]
    L = AddressFirstLinker()
    L.build(parcels)
    return L


def test_address_match_stops_owner():
    # address matches P1 even though the permit owner is ambiguous -> owner NEVER runs
    row = _linker().link(PermitRecord(permit_id="1", address="100 OAK ST",
                                      zip="78701", owner="CITY OF AUSTIN"))
    assert row["match_tier"] == "address_matched"
    assert row["decision_stage"] == "address"
    assert row["owner_score"] == ""        # blank proves owner stage did not run

def test_owner_rescue_single_parcel():
    row = _linker().link(PermitRecord(permit_id="2", address="999 NOWHERE LN",
                                      zip="00000", owner="JOHN A SMITH"))
    assert row["match_tier"] == "owner_rescued"
    assert row["parcel_owner"] == "JOHN A SMITH"
    assert row["decision_stage"] == "owner"

def test_owner_ambiguous_many_parcels():
    # CITY OF AUSTIN owns 4 parcels (> 3) -> ambiguous, not auto-matched
    row = _linker().link(PermitRecord(permit_id="3", address="999 NOWHERE LN",
                                      zip="00000", owner="CITY OF AUSTIN"))
    assert row["match_tier"] == "owner_ambiguous"

def test_unmatched_single_token_owner():
    row = _linker().link(PermitRecord(permit_id="4", address="999 NOWHERE LN",
                                      zip="00000", owner="SMITH"))
    assert row["match_tier"] == "unmatched"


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
