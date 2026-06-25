# Method 1 — APN Match (parcel number)

**Primary key.** The Assessor Parcel Number is the authoritative identifier; when
present and valid it links a permit to exactly one parcel.

- Code: [`scripts/run_apn_match.py`](../scripts/run_apn_match.py),
  [`utils/apn.py`](../utils/apn.py)
- Coverage: **85.06%** (2,008,815 / 2,361,771 permits)
- Precision: **≈100%** (exact key; average match score 100)

---

## Purpose
Match a permit to a parcel by parcel number alone — the strongest, cheapest signal.

## Inputs
| Side | Column | Example |
|---|---|---|
| Parcel | `ParcelNumberAlternate` (14-digit geo ID) | `01433602060000` |
| Permit | `TCAD ID` (10-digit) | `0143360206` |

> ⚠️ Do **not** use the parcel's `ParcelNumberRaw` — it's a 6-digit *account*
> number that does not align with the permit's TCAD ID. Using it makes coverage
> look near-zero. The correct join column is `ParcelNumberAlternate`.

## Algorithm
1. **Canonicalize** both numbers (`utils/apn.canonical_apn`): strip every
   non-digit, then take the **first 10 digits**. The parcel's trailing 4 digits
   are a sub-parcel/unit suffix in Travis County.
   - `01433602060000` → `0143360206`
   - `0143360206` → `0143360206` → they join.
2. **Index** all parcel canonical APNs in a `set` (O(1) membership).
3. For each permit, canonicalize its `TCAD ID`; **matched** if it is in the set.

```python
def canonical_apn(raw):
    if raw is None or isinstance(raw, float):   # NaN guard
        return ""
    digits = re.sub(r"\D", "", str(raw))
    return digits[:10] if len(digits) > 10 else digits
```

## Parameters
- Canonical base length = **10 digits** (Travis County). Other counties may use a
  different width — make this county-configurable before reuse.

## Results
- **Coverage 85.06%.** Confidence 100 for every match (exact equality).
- Of the 352,956 permits APN missed, the cause is a **missing/invalid key**, not a
  wrong match (blank `TCAD ID` ≈ 1%, plus 7-digit/odd IDs and parcels absent from
  this extract).

## Failure modes
- Blank or malformed `TCAD ID` (7-digit, 6-digit, 9-digit variants).
- Permit references a parcel that is **re-platted / annexed / historical** and no
  longer in the current extract.
- Sub-parcel ambiguity: condo units share a 10-digit base, so the canonical key
  cannot distinguish unit 101 from 102 in the same building.

## Improvements
- Add a county rule for **non-10-digit TCAD IDs** (e.g. left-pad 7-digit forms).
- Keep the **full 14-digit APN** alongside the base to disambiguate condo units.
- Cross-walk `ParcelNumberPrevious` to recover re-platted parcels.

## Run
```bash
python -m scripts.run_apn_match      # -> output/apn_matches.xlsx
```
