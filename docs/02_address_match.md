# Method 2 — Address Match

**Strongest complement to APN.** Rescues 156,526 permits that APN misses — more
than any other signal.

- Code: [`scripts/run_address_match.py`](../scripts/run_address_match.py),
  [`parcel_linkage.py`](../parcel_linkage.py)
- Coverage: **81.04%** (1,914,081 permits)
- Precision: **96.31%** vs APN ground truth

---

## Purpose
Match on the normalized street address when APN is missing or to corroborate it.

## Inputs
| Side | Columns |
|---|---|
| Parcel | `PropertyAddressFull`, `PropertyAddressZIP` |
| Permit | `Original Address 1`, `Original Zip` |

## Algorithm
1. **Normalize** each address with `parcel_linkage.normalize_address`: expand
   abbreviations (`RD→ROAD`, `CV→COVE`, …), parse out street number / name /
   suffix, upper-case. Handles messy inputs like
   `10803 Love Bird Cove   C .00000`.
2. **Block** parcels by **(ZIP-5, street-number)** — a small candidate bucket.
3. For a permit, look up its `(ZIP, number)` bucket and compute the **fuzzy
   street-name similarity** (RapidFuzz `token_sort_ratio`) against each candidate.
4. **Matched** if the best similarity ≥ **88** (street number must already equal,
   via the block key).

```python
best = max(fuzz.token_sort_ratio(permit_name, cand_name)
           for cand_name in by_block.get((zip5, number), []))
matched = number != "" and best >= 88
```

## Parameters
- `NAME_THRESHOLD = 88` — fuzzy street-name cutoff. Justification: after
  normalization, true matches score ≥ 88 even with abbreviation/typo noise;
  different streets on the same block-number rarely do. Lower to ~85 for noisier
  feeds, raise to ~92 to tighten precision.

## Results
- **Coverage 81.04%**, **precision 96.31%** (of permits where APN and Address both
  fired, 1,692,718 / 1,757,555 picked the same parcel).
- Of permits APN missed, Address rescues **156,526** (the largest rescue).

## Failure modes
- Blank/garbled `Original Zip` (the blocking key) → candidates not found.
- Unit/suite clutter and address **ranges** not normalized before blocking.
- New construction whose address isn't in the assessor extract yet.
- A small share of disagreements are sub-parcel collapse (shared 10-digit APN).

## Improvements
- **ZIP-less fallback block**: (street-number + fuzzy street-name within city) for
  permits with a bad ZIP.
- Normalize unit/suite tokens and street ranges before blocking.
- Offline **ZIP append** from a local street→ZIP table for blank-ZIP permits.

## Run
```bash
python -m scripts.run_address_match  # -> output/address_matches.xlsx
```
