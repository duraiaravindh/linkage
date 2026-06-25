# Per-Method Match Diagnostics

Every permit classified as **matched** or a **specific reason for not matching**,
per method, over the full file (2,361,771 permits → 447,568 parcels).
Source: `scripts/run_match_diagnostics.py` → `output/match_diagnostics.xlsx`.

Two kinds of non-match throughout:
- **Data gap** — the parcel isn't in `parcel.csv`, or the permit field is
  blank/garbled. Not fixable by the matcher.
- **Matcher-addressable** — the parcel is present but the algorithm didn't link
  it (normalization, threshold, radius). Fixable.

---

## 1. APN — 86.39% matched (2,040,337)

| Outcome | Count | % | Type |
|---|---|---|---|
| ✅ matched — geo APN (10-digit) | 2,008,815 | 85.06% | — |
| ✅ matched — account # (6-digit) | 31,522 | 1.33% | — |
| ❌ parcel absent (geo id not in file) | 186,323 | 7.89% | data gap |
| ❌ parcel absent (account not in file) | 71,991 | 3.05% | data gap |
| ❌ blank TCAD ID | 63,120 | 2.67% | data gap |

**Reasons.** Every APN non-match is a **data gap**: the key is blank, or it points
to a parcel absent from the file (10.94% combined). APN never mis-matches.
**Improve:** obtain a complete parcel file (recovers the 10.94% absent);
nothing matcher-side remains.

---

## 2. Address — 81.04% matched (1,914,081)

| Outcome | Count | % | Type |
|---|---|---|---|
| ✅ matched | 1,914,081 | 81.04% | — |
| ❌ street-name mismatch (block exists) | 271,349 | 11.49% | **matcher-addressable** |
| ❌ no parcel at this ZIP+number | 144,499 | 6.12% | data gap |
| ❌ blank / unparseable address | 29,521 | 1.25% | data gap |
| ❌ blank ZIP (cannot block) | 2,321 | 0.10% | partly fixable |

**Reasons.** The big one is **street-name mismatch (11.49%)** — but a sample
analysis (`scripts/analyze_address_mismatch.py`) shows it is **mostly NOT a
normalization gap**:
- **60.7% score < 60** → genuinely *different* streets sharing a ZIP+number.
- Near-misses are things like `EAST 21ST` vs `EAST 20TH`, `AVENUE F` vs
  `AVENUE G` — different streets. Matching them would be a *false positive*.
- Mechanism: when a permit's true parcel is **absent**, the (ZIP, number) block
  still holds same-number parcels on *other* streets, and the fuzzy picks the
  nearest wrong one. So this bucket is largely **"true parcel absent" in disguise**.

**Genuinely recoverable subset** (top differing tokens): `1/2` half-address
(`1/2 TILLERY ST` vs `TILLERY ST`, ~4.3k), leading directionals
(`WEST BLACK LOCUST DR` vs `BLACK LOCUST DR`), and missing-suffix cases. Highway /
frontage formats (`SVRD`, `IH`, `NB/SB`, `INTERSTATE`, `FM`) are a large, messy
category needing dedicated normalization.

**Improve:**
- Switch the scorer to **`token_set_ratio ≥ 88`** — recovers **~16%** of mismatches
  (~43k full-file) by handling the `1/2`/directional/subset cases, and does **not**
  falsely recover the numbered/lettered-street pairs (their differing tokens are
  full words and stay below 88). **The safe, high-value fix.**
- **ZIP-less fallback block** for the blank-ZIP 2,321 and bad-ZIP cases.
- Do **not** simply lower the 88 threshold — it would mis-match different streets.
- The 6.12% "no parcel at block" and the <60 mismatches are mostly the
  absent-parcel **data gap**, not fixable matcher-side.

---

## 3. Geo — 72.28% matched (1,707,057)

| Outcome | Count | % | Type |
|---|---|---|---|
| ✅ matched (≤ 50 m) | 1,707,057 | 72.28% | — |
| ❌ blank coordinates | 311,642 | 13.20% | data gap (fixable by geocoding) |
| ❌ no parcel near coordinates | 204,115 | 8.64% | data gap |
| ❌ nearest parcel > 50 m | 138,957 | 5.88% | **partly matcher-addressable** |

**Reasons.** **Blank coordinates (13.2%)** is the largest — no input to match on.
**No parcel nearby (8.64%)** means that area's parcels aren't in the file (data
gap). **Nearest > 50 m (5.88%)** is the tunable part: rooftop-vs-centroid offset
or sparse rural parcels just beyond the radius.
**Improve:**
- **Geocode the blank-coordinate permits** from their address (offline) → unlocks
  up to 13.2%.
- **Point-in-polygon** against real parcel geometry instead of a 50 m radius →
  recovers much of the 5.88% and removes the threshold guesswork.
- Property-type-aware radius (wider rural) for the rest of the > 50 m bucket.

---

## 4. Legal — 64.88% matched (1,532,244)

| Outcome | Count | % | Type |
|---|---|---|---|
| ✅ matched (score ≥ 85) | 1,532,244 | 64.88% | — |
| ❌ subdivision not in parcels | 399,303 | 16.91% | data gap |
| ❌ blank legal description | 243,963 | 10.33% | data gap |
| ❌ lot/block mismatch (subdivision found) | 183,527 | 7.77% | mostly correct rejection |
| ❌ unparseable (metes/abstract/freeform) | 2,734 | 0.12% | **matcher-addressable** |

**Reasons.** **Subdivision not in parcels (16.91%)** — the permit's subdivision
doesn't exist in the file (data gap, the absent-parcel problem again). **Blank
legal (10.33%)** — no input. **Lot/block mismatch (7.77%)** — the subdivision was
found but no parcel shares the lot/block at score ≥ 85; this is mostly a **correct
rejection** (a different lot is a different parcel), and the precision filter
working as intended.
**Improve:**
- Index **condos by (subdivision_key, unit)** so unit permits match precisely
  (some of the lot/block-mismatch bucket is unmatched condos).
- Strengthen the **abstract/survey** path (the 0.12% unparseable + some blanks).
- Legal is a **confirmer**: its non-matches are overwhelmingly data gaps, not
  algorithm faults.

---

## 5. Cross-method summary — the one dominant reason

Stack the "parcel/subdivision absent" reasons across methods and the picture is
unmistakable — the **same root cause** recurs everywhere:

| Method | "absent from file" reason | Share |
|---|---|---|
| APN | parcel absent (geo + account) | 10.94% |
| Address | no parcel at ZIP+number | 6.12% |
| Geo | no parcel near coordinates | 8.64% |
| Legal | subdivision not in parcels | 16.91% |

> **The biggest lever is a complete parcel file**, not algorithm changes.

The genuinely **matcher-addressable** buckets, in priority order:
1. **Address street-name mismatch — 271,349 (11.49%)** → normalization audit.
2. **Geo blank coordinates — 311,642 (13.2%)** → offline geocoding.
3. **Geo nearest > 50 m — 138,957 (5.88%)** → point-in-polygon / radius tuning.
4. **Legal condo/abstract handling** → unit index + abstract path.

Data-quality (blank input) buckets are recoverable only by mining the permit
**Description** field or external enrichment: blank coords 13.2%, blank legal
10.3%, blank TCAD 2.7%, blank address 1.25%.
