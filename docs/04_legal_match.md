# Method 4 — Legal Description Match

**Highest-precision confirmer.** The hardest field to parse, but very precise when
it fires. Adds little *uniquely* (most legal-matchable permits also match by APN
or address), so its value is corroboration, not rescue.

- Code: [`scripts/run_legal_match.py`](../scripts/run_legal_match.py),
  [`utils/legal.py`](../utils/legal.py)
- Coverage: **64.88%** (1,532,244 permits)
- Precision: **93.84%** vs APN ground truth (average match score 99.9)

---

## Purpose
Match on the legal description (lot / block / subdivision, condo unit, abstract /
survey) regardless of how it's written.

## Inputs
| Side | Columns |
|---|---|
| Parcel | structured: `LegalSubdivision`, `LegalBlock1`, `LegalLotNumber1`, `LegalSection`, `LegalPhase`, `LegalUnit` (falls back to free-text `LegalDescription`) |
| Permit | free text: `Property Legal Description` |

## The core problem: token order
The same parcel is written differently across sources:
```
parcel : LOT 6 BLK G RIVER PLACE SEC 3      (lot first)
permit : RIVER PLACE PHS 3 BLK G LOT 6      (subdivision first)
```
String comparison fails. Solution: **parse into order-independent components**,
then compare component-by-component.

## Algorithm
1. **Parse** (`parse_legal`) into canonical components:
   `{lots(set), block, subdivision_key, section, phase, unit, building,
   abstract, survey, acres, scenario}`. Normalization includes:
   - roman numerals after SEC/PHASE (`II`→2),
   - number words after a keyword (`LOT SIX`→`LOT 6`),
   - subdivision **key** = name minus qualifiers (`SEC/PHS/ADDN/AMD/REPLAT/
     REVISED/FINAL PLAT/…`) and digits, lower-cased,
   - lots as a **set**: `1 & 2`→`{1,2}`, `10-12`→`{10,11,12}`, `16A`→`{16A}`.
2. **Index** parcels by `(subdivision_key, lot)` (and `subdivision_key` for the
   no-lot / condo fallback).
3. For a permit: resolve its `subdivision_key` (exact, or RapidFuzz
   `token_sort_ratio ≥ 90` fallback), pull candidates sharing a lot, and **score**
   each with `match_legal`.
4. **Matched** if best score ≥ **85**.

### Scoring (`match_legal`, normalized over applicable fields)
| Field | Weight |
|---|---|
| Lot (set overlap) | 40 |
| Block | 25 |
| Subdivision (fuzzy ≥ 90) | 25 |
| Section / Phase | 10 |

Fields absent on both sides are **NA** (don't penalize). Scenario families:
`LOT_BLOCK_SUBDIV`, `LOT_SUBDIV`, `CONDO_UNIT` (unit/building/name),
`ABSTRACT_SURVEY` (abstract#/surveyor/acreage), `SUBDIV_ONLY` (capped at 50).

## Parameters
- `MIN_SCORE = 85` — chosen so **lot + subdivision must agree** (and block when
  both present); a different lot/block in the same subdivision is rejected. (The
  orchestrator uses 60 because other signals corroborate there.)
- `SUBDIV_THRESHOLD = 90` — fuzzy subdivision cutoff.

## Performance
A naive pass was ~4 hours. Three optimizations bring it to **~10 minutes**:
memoized fuzzy fallback (once per distinct subdivision key), `(subdivision_key,
lot)` candidate narrowing, and a **per-distinct-legal-text result cache**
(duplicate properties are free lookups).

## Results
- **Coverage 64.88%**, **precision 93.84%**.
- Beyond APN+Address it adds only **+9,097** uniquely — it's a confirmer, not a
  primary rescuer.

## Failure modes
- ~13% of permits have a **blank** legal description.
- **Abstract/survey** (rural, unplatted) and **freeform/metes** formats are
  inherently weak.
- Condo permits currently fall back to scanning the subdivision bucket.

## Improvements
- Index condos by **(subdivision_key, unit)** for precise + fast condo matching.
- Strengthen the **abstract/survey** path (abstract# + surveyor name + acreage).
- Keep legal as a **precision booster** in the decision rule, not a rescuer.

## Run
```bash
python -m scripts.run_legal_match    # -> output/legal_matches.xlsx
```
