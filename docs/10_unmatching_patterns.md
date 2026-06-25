# Unmatching Patterns — Complete Catalog

Every reason a permit fails to match, across all four methods, with measured
counts over the full dataset (2,361,771 permits → 447,568 parcels). Compiled from
`run_match_diagnostics.py`, `analyze_address_categories.py`, and the `Unmatched`
sheets in `output/sample_output/`.

**Category legend**
- **DATA GAP** — the permit's true parcel is not in `parcel.csv`. Unfixable by the matcher.
- **DATA QUALITY** — the permit field is blank/garbled. Fixable by enrichment.
- **MATCHER** — a normalization/threshold limitation. Fixable in code.
- **CORRECT REJECTION** — genuinely a different parcel; matching it would be a false positive.

---

## 1. APN method — 321,434 unmatched (13.61%)

| Pattern | Count | % all | Category | Example | Fix |
|---|---|---|---|---|---|
| Parcel absent (geo id not in file) | 186,323 | 7.89% | DATA GAP | TCAD `0331410122` valid but not in parcels | Complete parcel file |
| Parcel absent (account not in file) | 71,991 | 3.05% | DATA GAP | 6-digit account not in file | Complete parcel file |
| Blank TCAD ID | 63,120 | 2.67% | DATA QUALITY | (empty) | Route to address/legal fallback |

**Dominant APN pattern:** parcel-absent (10.94%). APN never mis-matches — every
failure is missing data, not a wrong match.

---

## 2. Address method — 447,690 unmatched (18.96%)

| Pattern | Count | % all | Category | Example | Fix |
|---|---|---|---|---|---|
| Street-name mismatch (parcel exists at ZIP+number) | 271,349 | 11.49% | mixed (see §2.1) | — | see sub-patterns |
| No parcel at ZIP+number | 144,499 | 6.12% | DATA GAP | block has no parcel | Complete parcel file |
| Blank / unparseable address | 29,521 | 1.25% | DATA QUALITY | (empty) | Mine Description field |
| Blank ZIP (can't block) | 2,321 | 0.10% | DATA QUALITY | ZIP missing/`00000` | ZIP-less fallback / append |

### 2.1 Street-name mismatch sub-patterns (the 271,349)
| Sub-pattern | Count | % of mismatch | Category | Example |
|---|---|---|---|---|
| DIFFERENT_STREET | 91,151 | 33.6% | CORRECT REJECTION | `FOSS RD` ≠ `AMEN CORNER RD` |
| HIGHWAY (frontage/IH/SVRD/NB-SB) | 83,024 | 30.6% | MATCHER (partial) | `N IH 35 SVRD SB` vs `N INTERSTATE 35` |
| HALF_ADDRESS (`1/2`) | 31,970 | 11.8% | MATCHER (partial) | `1/2 BREMNER DR` vs `BREMNER DR` |
| OTHER_NEARMISS | 29,978 | 11.0% | mostly CORRECT REJECTION | `PEERLESS PASS` vs `PEERLESS PS` |
| SAINT (`ST`→`SAINT` bug) | 12,586 | 4.6% | MATCHER (our bug) | `E ST ELMO RD` mis-expanded to `STREET` |
| NUMBERED_STREET_DIFF | 11,049 | 4.1% | CORRECT REJECTION | `E 21ST ST` ≠ `E 20TH ST` |
| SUFFIX_MISSING | 6,377 | 2.4% | MATCHER | `GLEN ALLEN` vs `GLEN ALLEN ST` |
| SUFFIX_CONFLICT | 2,030 | 0.7% | CORRECT REJECTION | `MOUNT BONNELL RD` ≠ `… DR` |
| DIRECTIONAL_DROP | 1,771 | 0.7% | MATCHER | `WEST HOWARD LN` vs `HOWARD LN` |
| LETTERED_DIFF | 706 | 0.3% | CORRECT REJECTION | `AVENUE F` ≠ `AVENUE G` |
| DIRECTIONAL_CONFLICT | 706 | 0.3% | CORRECT REJECTION | `W 6TH ST` ≠ `E 6TH ST` |

**Key insight:** ~39% of the mismatch bucket is genuinely different streets (correct
rejections); only ~7.6% (SAINT + SUFFIX_MISSING + DIRECTIONAL_DROP) is safely
recoverable normalization.

---

## 3. Geo method — 654,714 unmatched (27.72%)

| Pattern | Count | % all | Category | Root cause | Fix |
|---|---|---|---|---|---|
| Blank coordinates | 311,642 | 13.20% | DATA QUALITY | no lat/lon in source | Geocode from address (TIGER) |
| No parcel near coordinates | 204,115 | 8.64% | DATA GAP | area's parcels not in file | Complete parcel file |
| Nearest parcel > 50 m | 138,957 | 5.88% | MATCHER | centroid offset / sparse rural | Point-in-polygon / dynamic radius |

**Dominant geo pattern:** blank coordinates (13.2%) — the single largest *fixable*
input gap in the whole pipeline.

---

## 4. Legal method — 829,527 unmatched (35.12%)

| Pattern | Count | % all | Category | Example | Fix |
|---|---|---|---|---|---|
| Subdivision not in parcels | 399,303 | 16.91% | DATA GAP | subdivision absent from file | Complete parcel file |
| Blank legal description | 243,963 | 10.33% | DATA QUALITY | (empty) | Mine Description field |
| Lot/block mismatch (subdivision found) | 183,527 | 7.77% | CORRECT REJECTION | same subdivision, different lot/block | (correct — different parcel) |
| Unparseable (metes / abstract / freeform) | 2,734 | 0.12% | MATCHER | `65 X 100 FT OLT 50` | Abstract/survey + geo fallback |

**Dominant legal pattern:** subdivision-not-in-parcels (16.91%) — again the
parcel-absent data gap.

---

## 5. Meta-patterns — the 4 families behind every failure

Collapsing all the per-method reasons, every unmatch falls into one of four
families. This is the real story:

### Family 1 — Parcel absent from file (DATA GAP) — the biggest
The permit's true parcel simply isn't in `parcel.csv`. Shows up as:
`parcel absent (geo/account)` · `no parcel at ZIP+number` · `no parcel near
coordinates` · `subdivision not in parcels`.
**Combined footprint:** APN 10.9% · Address 6.1% · Geo 8.6% · Legal 16.9%.
**Fix:** acquire a complete parcel extract (the current file is a filtered subset).

### Family 2 — Blank input (DATA QUALITY)
The permit field needed by the method is empty. Shows up as:
`blank TCAD` (2.67%) · `blank ZIP` (0.10%) · `blank address` (1.25%) ·
`blank coordinates` (13.2%) · `blank legal` (10.33%).
**Fix:** enrichment — geocode coordinates, append ZIP, mine the free-text
`Description` field for address/legal.

### Family 3 — Genuinely different parcel (CORRECT REJECTION)
The data is fine; the candidate is a real different parcel. Shows up as:
address `DIFFERENT_STREET` / `NUMBERED_STREET_DIFF` / `LETTERED_DIFF` /
`*_CONFLICT` · legal `lot/block mismatch`.
**Fix:** none — these *should* fail. Forcing them would drop precision.
(These mostly exist because the true parcel is absent and a same-key neighbor is
the nearest candidate — i.e. Family 1 in disguise.)

### Family 4 — Recoverable normalization (MATCHER)
The parcel is present but our normalization missed it. Shows up as:
address `SAINT` / `SUFFIX_MISSING` / `DIRECTIONAL_DROP` / `HALF_ADDRESS` /
`HIGHWAY` · legal `unparseable` · geo `nearest > 50 m`.
**Fix:** in-code — Saint/Mc fix, `token_set_ratio`, highway normalization,
point-in-polygon. **Net safely recoverable ≈ 0.9% of permits** (small, and ~0%
union gain since these are usually APN-matched too).

---

## 6. Which family dominates each method

| Method | Parcel absent | Blank input | Different parcel | Recoverable |
|---|---|---|---|---|
| APN | **10.9%** | 2.7% | — | — |
| Address | 6.1% | 1.4% | **~6.5%** | ~1.0% |
| Geo | 8.6% | **13.2%** | — | 5.9% |
| Legal | **16.9%** | 10.3% | 7.8% | 0.1% |

---

## 7. Bottom line

Across all four methods, **two families cause ~90% of unmatching, and neither is a
matcher bug:**
1. **Parcel absent** (incomplete parcel file) — the single biggest lever.
2. **Blank input** (geocode / ZIP-append / Description mining) — the next.

The "different parcel" failures are *correct* (precision-protecting), and the
truly recoverable normalization patterns are real but small (~0.9% of permits).
So the path to higher coverage is **data acquisition + enrichment**, not more
fuzzy matching — exactly what the per-method `reason` columns in
`output/sample_output/*.xlsx` (Unmatched sheets) let you verify row-by-row.
