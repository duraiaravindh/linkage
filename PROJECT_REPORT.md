# Permit → Parcel Linkage — Project & Methods Report

**Scope:** link 2,361,771 Austin building permits to 447,568 Travis County (ATTOM) assessor parcels.
**Constraint:** fully offline and deterministic — pure Python, no AI, no network calls anywhere in the data path.

---

## 1. Purpose of the work

A permit record arrives carrying *some subset* of identifying details — a parcel
number, a street address, GPS coordinates, a legal description, an owner name, a
recording reference. Each kind of detail is an independent way to point at a
physical parcel. The system runs a dedicated matcher ("signal") for each detail a
record happens to have, then decides which assessor parcel the evidence points to.

Two questions are answered:

1. **"Given this one permit, which parcel is it — and why?"** → the per-record
   pipeline (`orchestrator.py` + `signals/`), which combines evidence into one
   confidence score.
2. **"How many of all 2.3M permits can we link, and by which method?"** → the
   scaled evaluators and the hierarchical production pipeline
   (`scripts/run_*_match.py`, `scripts/final_linkage.py`).

---

## 2. The single most important concept — the canonical APN join key

The same parcel is written differently across sources:

```
parcel.csv   ParcelNumberAlternate = "01433602060000"   (14 digits)
permits.csv  TCAD ID               = "0143360206"       (10 digits)
```

`utils/apn.py::canonical_apn()` reduces both to a **10-digit base**: strip every
non-digit, then take the first 10 (the trailing 4 are a sub-parcel / unit
suffix in Travis County). Both collapse to `0143360206`, so they join.

```
"01433602060000" -> "0143360206"
"0143-3602-06"   -> "0143360206"
"0143360206"     -> "0143360206"
```

> Trap avoided: `parcel.csv` also has `ParcelNumberRaw`, a 6-digit *account*
> number that does NOT align with the permit TCAD ID. Using it as the key would
> make linkage look near-zero. The correct geo key is `ParcelNumberAlternate`.

---

## 3. Architecture — two subsystems

### (a) Per-record signal pipeline — link one record at a time
`orchestrator.py` walks a single record through the signals in priority order,
accumulating a combined confidence and stopping early once it is certain.

### (b) Scaled evaluation & production linkage — process the whole file
`scripts/run_*_match.py` measure each signal's raw power over all permits;
`scripts/final_linkage.py` runs a hierarchical, stop-at-first-match pipeline
over the full file and produces the final linked output.

---

## 4. Code file inventory

### Root
| File | Purpose |
|---|---|
| `orchestrator.py` | Per-record pipeline: runs signals P→A→B→D→C→E→F, aggregates confidence, assigns a tier, writes the result. |
| `parcel_linkage.py` | Address normalizer reused everywhere: expands abbreviations, detects ranges, extracts number/street/unit/city/state/zip, scores input cleanliness. |
| `quality_checker.py` | Data-quality checks over the feeds. |
| `README.md` / `COVERAGE_REPORT.md` | Architecture overview / combined coverage results. |

### `config/`
| File | Purpose |
|---|---|
| `config/settings.py` | Thresholds: auto-accept (90); tiers A≥85, B≥65, C≥40, D≥0; geo radius 75 m; owner-name cutoff 0.80; value-sanity ratios 0.20–5.00. |

### `signals/offline/` — the per-record matchers
| File | Signal | Detail | Strength |
|---|---|---|---|
| `base.py` | — | shared result shape | — |
| `signal_p_apn.py` | **P** | parcel number (APN) | primary key, conf 99 |
| `signal_a_address.py` | **A** | street address | strong |
| `signal_b_geo.py` | **B** | GPS coordinates | strong |
| `signal_c_legal.py` | **C** | legal description | strong |
| `signal_d_entity.py` | **D** | owner / entity name | weak alone, good corroborator |
| `signal_e_recording.py` | **E** | recording reference; also extracts owner+legal for C/D to chain | authoritative |
| `signal_f_value.py` | **F** | value sanity check (never matches; flags out-of-band ratio) | validation only |

### `utils/` — shared library
| File | Purpose |
|---|---|
| `utils/apn.py` | APN canonicalization (10-digit base). |
| `utils/legal.py` | The one place legal descriptions are parsed and compared: `parse_legal`, `components_from_parts`, `parcel_components`, `subdiv_key`, `match_legal`. |
| `utils/assessor.py` | In-memory parcel index + lookups: `find_by_apn`, `find_by_address`, `find_by_geo`, `find_by_owner`, `find_by_legal_components`, `find_by_recording`. |
| `utils/parsers.py` | `parse_parcel` / `parse_permit` — extract fields by content pattern from raw rows. |
| `utils/confidence.py` | Noisy-OR aggregation + corroboration boost; tier mapping. |
| `utils/signal_eval.py` | Plumbing for the scaled evaluators: load parcels, stream permits in 400k chunks, `Collector`, 3-sheet Excel writer. |
| `utils/result_writer.py` | Writes orchestrator results as JSONL. |

### `data/`
| File | Purpose |
|---|---|
| `data/sample_austin.py` | Real fixture: one Travis parcel + five Austin permits (all 10803 Love Bird Cv). |

### `scripts/` — entry points (`python -m scripts.<name>`)
| File | Purpose |
|---|---|
| `final_linkage.py` | **The production deliverable** — hierarchical APN→Address→Legal→Geo with out-of-county filtering and the Matched/Unmatched/OutOfCounty/Summary workbook. |
| `run_apn_match.py` | Single-signal APN evaluation over the full file. |
| `run_address_match.py` | Single-signal address evaluation. |
| `run_legal_match.py` | Single-signal legal evaluation. |
| `run_geo_match.py` | Single-signal geo evaluation. |
| `run_signal.py` | Run one pipeline signal in isolation on the sample (inspection). |
| `link_permits.py` | Orchestrator demo on the Austin sample. |
| `run_match_diagnostics.py`, `run_diagnostics_framework.py`, `run_coverage_matrix.py`, `run_precision_check.py` | Diagnostics that back the `docs/` analysis. |
| `run_method_lists.py`, `build_method_excels.py`, `build_apn_pairs.py`, `run_rich_pairs.py`, `run_austin.py` | Output packaging / per-method & per-city exports. |
| `analyze_address_mismatch.py`, `analyze_address_categories.py` | One-off exploratory address-mismatch analyses (produced `docs/09`). |

### `docs/`
Ten numbered analyses: per-method (01–04), coverage gaps (05), diagnostics (06),
engineering roadmap (07), geo redesign (08), address normalization (09),
unmatching patterns catalog (10).

---

## 5. The matching methods — in detail

There are **four primary methods** used at scale (APN, Address, Legal, Geo) plus
the orchestrator's seven signals (which include owner, recording, and value).
Below is exactly how each decides a match.

### 5.1 APN match (confidence 100) — exact key lookup

**Index built from parcels:**
- `by_apn`: `canonical_apn(ParcelNumberAlternate)` → parcel APN
- `by_acct_int`: `int(ParcelNumberRaw account digits)` → parcel APN

**Per permit (from `TCAD ID`):**
1. `digits = re.sub(r"\D", "", tcad_id)` — strip non-digits.
2. **Geo-APN path** — if `len(digits) >= 10`: take first 10 (`canonical_apn`) and
   look up in `by_apn`.
3. **Account path** — else if digits present: `int(digits)` looked up in
   `by_acct_int` (integer compare makes it leading-zero safe).
4. Match → confidence/score **100** (exact). No fuzzing.

**Why it is the primary key:** it is an exact set lookup, ~100% precision. It
carries ~85% of all permits.
**Why it misses ~15%:** blank TCAD (~2.67%), malformed/short IDs (~4.38%), or the
parcel simply not being in the extract (~8%, a data-completeness gap, not an
algorithm failure).

### 5.2 Address match (confidence 95) — block + fuzzy street name

**Cleanup (`clean_address`)** applied to BOTH permit and parcel addresses so they
canonicalize identically:
- remove unit/apt/suite/bldg/room/lot tokens and direction suffixes (NB/SB/EB/WB)
- drop `1/2` and `HALF`
- `IH` → `INTERSTATE`, `SVRD` → `SERVICE ROAD`
- `SAINT` → `ST` on both sides (so `ST JOHNS` permit and `SAINT JOHNS` parcel align)
- `MC CALL` → `MCCALL`
Then `parcel_linkage.normalize_address()` expands abbreviations (`RD→ROAD`,
`CV→COVE`, `N→NORTH`…) and extracts `(street_number, STREET_NAME, full)`.

**Three indexes from parcels:** `by_block[(zip5, num)]`, `by_num_name[(num,name)]`,
`by_num[num]`.

**Per permit — three escalating levels, first to clear threshold wins:**
1. **ZIP + number** block → fuzzy name; accept if score ≥ **88**.
2. **number + street name** → accept if ≥ **88**.
3. **number only** → accept if ≥ **95** (stricter, fewer constraints).

**Fuzzy scorer** (rapidfuzz): `max(token_sort_ratio, token_set_ratio)`.
`partial_ratio`/`ratio` are deliberately NOT used — they inflated different
streets at the same house number (e.g. `1905 EAST 21ST` vs `1905 WEST 41ST` → 90),
causing false matches.

**Precision ~96.3% vs APN.** Main misses: blank/garbled ZIP (the blocking key),
genuinely different streets (correct rejections), and parcels absent from file.

### 5.3 Legal-description match (confidence 90) — order-independent components

Legal descriptions are the hardest detail because the **same parcel is written in
different token orders**:

```
parcel form :  LOT 6 BLK G RIVER PLACE SEC 3      (lot first)
permit form :  RIVER PLACE PHS 3 BLK G LOT 6      (subdivision first)
```

A string compare fails, so each side is parsed into an **order-independent
component dict** and compared field by field.

**`parse_legal(text)` extracts:** `lots` (a *set* — `16&17`→{16,17}, `15-16`→
{15,16}, `16A`→{16A}), `block`, `subdivision` + `subdivision_key`, `section`,
`phase`, `unit`, `building`, `abstract`, `survey`, `acres`, `multi`, and a
`scenario`. Number-words/roman numerals are digitized only right after a
structural keyword (so `FIVE OAKS` / `NORTHWOOD III` subdivision names survive).

**`subdiv_key`** drops qualifier tokens (`ADDN`, `SEC`, `PHS`, `BLK`, `REPLAT`,
`UNIT`, `THE`, `OF`, …) and bare digits, lower-cases the rest — so `RIVER PLACE
SEC 3` and `RIVER PLACE` reduce to the same key `river place`.

**Indexing (parcels):** `by_subdiv[key]` and `by_kl[(key, lot)]`.

**Per permit:**
1. Parse the permit legal → components.
2. **Resolve the subdivision key:** exact key if present, else a fuzzy fallback
   `token_sort_ratio ≥ 90` against all parcel keys (memoized per distinct key).
3. **Narrow candidates** by `(resolved_key, lot)` — only score a handful of
   parcels, not the whole subdivision (condo/no-lot permits fall back to the
   whole subdivision bucket).
4. **Score** each candidate with `match_legal`; keep the best.
5. Accept if best score ≥ **85** (standalone, precise) — at 85, lot AND
   subdivision must agree (and block too when both carry one).

**`match_legal` scoring** — weights are normalized over only the fields present on
*both* sides ("applicable"):

| Scenario | Weights |
|---|---|
| LOT (+block) + subdivision | lot 40, block 25, subdivision 25, sec/phase 10 |
| Condo unit | unit 40, building 25, subdivision 25, sec/phase 10 |
| Abstract / survey | abstract 60, survey 30, acres 10 (acres within ±2%) |
| Subdivision only | `subdiv_ratio × 0.5`, capped at 50 (weak, no discriminator) |

`score = round(100 × agreed_applicable_weight / total_applicable_weight)`.
Lots match on **set overlap** (any common lot). Subdivision agreement requires
`subdiv_ratio ≥ 90`.

**Discriminator cap:** if block OR section/phase is present on both sides and they
**disagree**, the score is capped at **70** — a different block/section is a
different parcel even when lot + subdivision agree
(e.g. `MILWOOD SEC 27A LOT 17 BLK E` vs `SEC 12 LOT 17 BLK E`). This keeps
precision high (~93.8% vs APN).

### 5.4 Geo match (confidence 85) — grid-bucketed nearest neighbor

**Index (parcels):** project lat/lon to local metres
(`x = lon × 111320·cos(lat0)`, `y = lat × 110540`), bucket each parcel into a
**50 m grid cell** `(floor(x/50), floor(y/50))`.

**Per permit:**
1. Project the permit's lat/lon the same way.
2. Search its own cell + the 8 neighbours (3×3) for the nearest parcel by
   Euclidean distance (`math.hypot`).
3. Accept if nearest ≤ **50 m**.
4. `score = round(100 × (1 − distance/50))` — 0 m → 100, at the 50 m edge → ~0.

The 3×3 search guarantees the true nearest is found even when the permit sits
near a cell boundary. Precision ~96.6% vs APN.
**Misses:** blank coordinates (~13%, geocodable), no parcel near the point
(~8.6%, data gap), nearest > 50 m (~5.9%, rooftop-vs-centroid offset).

### 5.5 The orchestrator's other signals (per-record mode)

- **D — owner/entity** (`find_by_owner`): `SequenceMatcher` ratio after stripping
  corporate suffixes (LLC/LP/INC/REIT/…); accept ≥ 0.80. Confidence = `ratio×100`,
  capped at 60 if the owner holds multiple parcels (not discriminating alone).
- **E — recording**: exact match on instrument number (conf 98) or book+page
  (conf 90); also exposes the parcel's grantor + legal so C/D can chain off it.
- **F — value**: never matches. Sums assessed value across matched parcels and
  computes loan/assessed ratio; flags when outside **0.20–5.00** (possible
  wrong-parcel / cross-collateral). Runs last as a sanity gate.

### 5.6 Combining evidence (per-record confidence)

`utils/confidence.py` combines per-signal confidences with **noisy-OR**:

```
combined = 1 − ∏ (1 − pᵢ)          # pᵢ = signalᵢ confidence / 100
```

so two independent signals at 0.95 and 0.80 give ~0.99. Then a **corroboration
boost** when ≥2 signals vote for the same APN:

```
combined += (1 − combined) × 0.25 × (votes − 1)
```

The result maps to a tier (A ≥85 auto-accept, B ≥65, C ≥40, D <40). The
orchestrator **auto-accepts at 90**: once reached it stops escalating (skips
remaining matchers) but always runs F as a final check.

---

## 6. How a match happens end to end — `final_linkage.py`

The production pipeline is **hierarchical and stop-at-first-match**, strongest
method first, each stage running only on the previous stage's misses.

```
ALL PERMITS
   │  Rule: TCAD ID starts with 'R' → Williamson County
   ▼
REMOVE OUT_OF_COUNTY        (stored separately, excluded from coverage)
   ▼
APN MATCH      (conf 100) ──► matched ─┐
   ▼ (unmatched only)                  │
ADDRESS MATCH  (conf 95)  ──► matched ─┤
   ▼ (unmatched only)                  ├──► Matched sheet
LEGAL MATCH    (conf 90)  ──► matched ─┤
   ▼ (unmatched only)                  │
GEO MATCH      (conf 85)  ──► matched ─┘
   ▼ (unmatched only)
UNMATCHED                  ──► Unmatched sheet
```

**County filter (business rule):** permits whose `TCAD ID` starts with `R`
belong to Williamson County. The parcel inventory is Travis only, so these are
removed first into an **OUT_OF_COUNTY** bucket — using the TCAD ID, never the
city name (some Williamson permits carry `Original City = Austin`). They are
**excluded from every coverage calculation**.

**Coverage formula** (computed on valid Travis permits only):

```
Overall Linkage % = Total Linked / Valid Travis County Permits × 100
```

**Output — `output/final_linkage.xlsx`, four worksheets:**
- **Matched** — `PermitID, ParcelID, MatchMethod, Confidence, MatchScore,
  PermitAddress, ParcelAddress, PermitLegal, ParcelLegal`
- **Unmatched** — same 9 columns (tagged `UNMATCHED`, conf 0) + diagnostics
  (`TCAD_ID, PermitZip, Latitude, Longitude`) so failures can be triaged
- **OutOfCounty** — same schema, tagged `OUT_OF_COUNTY`
- **Summary** — totals, per-method counts/%, overall linkage %

**Performance:** the APN stage (≈85% of volume) is **vectorized** with pandas
`Series.map` over dict indexes; address/legal/geo stay row-wise but only run on
the shrinking remainder, using dict/grid buckets (no permit×parcel scans).
Any sheet exceeding Excel's ~1.05M-row cap is written in full to a companion CSV
under `output/final_linkage/` and truncated in the workbook (lossless).

Run:

```bash
python -m scripts.final_linkage
```

---

## 7. Results (standalone signal power, full dataset)

| Method | Coverage | Precision vs APN |
|---|---|---|
| APN | ~85–86% | ~100% (exact) |
| Address | 81.0% | 96.3% |
| Geo | 72.3% | 96.6% |
| Legal | 64.9% | 93.8% |
| **Union (any method)** | **93.3%** | — |

Because the methods overlap heavily (most legal/geo-matchable permits also match
APN), the hierarchical pipeline's total linkage is close to the union, and the
remaining ~6.7% is dominated by **parcel-file incompleteness** (the parcel simply
isn't in the extract), then **blank input** (enrichable), then a small slice of
genuinely-different parcels (correct rejections).

---

## 8. Known limitations

- Canonical APN collapses the 4-digit sub-parcel suffix, so ~22k parcels share a
  10-digit base; condo/unit-level linkage may need the full APN.
- Coverage is bounded by parcel-file completeness, not the matchers (matcher
  recall ≈100% on permits whose parcel IS in the file).
- The 10-digit APN rule is Travis-specific (`APN_BASE_LEN`); other counties need
  their own width.
- Highway/frontage-road addresses and abstract/survey legals are the weakest
  normalization areas.
