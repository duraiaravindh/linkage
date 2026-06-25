# Parcel Linkage (offline)

Link property records from **any** source — building permits, deeds, listings,
loan files — to the correct assessor **parcel**, using whatever identifying
details a record happens to carry: a parcel number, a street address, GPS
coordinates, a legal description, or an owner name.

Everything here is **offline and deterministic** — pure Python, no AI and no
network calls anywhere.

📚 **Per-method documentation:** [`docs/`](docs/) (one doc per signal).
📊 **Coverage & precision analysis:** [`COVERAGE_REPORT.md`](COVERAGE_REPORT.md).

---

## 1. The core idea

> A record arrives with some subset of property details. Each *kind* of detail
> is one way to identify a parcel. Run a dedicated matcher ("signal") for each
> detail the record has, combine their verdicts into a single confidence, and
> output the parcel the evidence points to.

The same record might give you an APN *and* an address *and* coordinates. Each is
an independent piece of evidence. If three of them point at the same parcel,
you're far more certain than if only one does. That "combine independent
evidence" idea is the heart of the system.

| Detail the record carries | Signal | Strength |
|---|---|---|
| Parcel number (APN / TCAD ID) | **P** | Primary key — near-certain |
| Street address | **A** | Strong |
| GPS coordinates | **B** | Strong |
| Legal description (lot/block/subdivision) | **C** | Strong |
| Owner / entity name | **D** | Weak alone, good corroborator |
| Recording reference (instrument, book/page) | **E** | Authoritative when present |
| A value to sanity-check | **F** | Validation only, never matches |

---

## 2. The canonical join key (APN)

The single most important concept. The same parcel is written differently across
sources:

```
assessor parcel.csv   ParcelNumberAlternate = "01433602060000"   (14 digits)
austin   permits.csv  TCAD ID               = "0143360206"       (10 digits)
```

`utils/apn.py` reduces both to a **canonical 10-digit base**: strip everything
that isn't a digit, then take the first 10 (the trailing 4 are a sub-parcel /
unit suffix in Travis County). Both collapse to `0143360206`, so they join.

> ⚠️ A trap we hit: `parcel.csv` also has a `ParcelNumberRaw` column, but that's
> a 6-digit *account* number that does **not** align with the permit TCAD ID.
> Using it would make linkage look near-zero. The correct key is
> `ParcelNumberAlternate`.

---

## 3. Two subsystems

The project does two related but distinct jobs.

### (a) Per-record signal pipeline — *link one record at a time*
`orchestrator.py` takes a single record and walks it through the signals,
accumulating confidence. This is for "given this one permit, which parcel is it?"
and for inspecting *why* a match was or wasn't made.

### (b) Standalone signal evaluation — *measure each signal's raw power*
`scripts/run_apn_match.py`, `run_address_match.py`, `run_legal_match.py`, and
`run_geo_match.py` each link **every** permit to a parcel using **one signal
only** (no orchestrator, no aggregation) and report coverage %, per-record score,
and matched/unmatched detail. This answers "how strong is APN vs Address vs Legal
vs Geo on their own?" and writes `output/signal_comparison.xlsx`.

---

## 4. Directory layout

```
linkage/
├── orchestrator.py          # per-record pipeline: runs signals, scores confidence
├── parcel_linkage.py        # address normalizer (core; reused everywhere)
│
├── config/
│   └── settings.py          # confidence thresholds, geo radius, name-match cutoff
│
├── signals/offline/         # rule-based matchers (the per-record pipeline)
│   ├── base.py                # shared result shape
│   ├── signal_p_apn.py        # P: parcel-number (APN)   [primary key]
│   ├── signal_a_address.py    # A: address
│   ├── signal_b_geo.py        # B: coordinates
│   ├── signal_c_legal.py      # C: legal description (uses utils/legal.py)
│   ├── signal_d_entity.py     # D: owner / entity
│   ├── signal_e_recording.py  # E: recording reference
│   └── signal_f_value.py      # F: value sanity check
│
├── utils/                   # shared library
│   ├── apn.py               # APN canonicalization (10-digit base)
│   ├── legal.py             # legal-description parse + scenario matching
│   ├── assessor.py          # in-memory parcel index (APN/geo/owner/legal lookups)
│   ├── parsers.py           # parse raw assessor / permit rows -> clean dicts
│   ├── signal_eval.py       # shared plumbing for the standalone eval scripts
│   ├── confidence.py        # confidence aggregation + tier assignment
│   └── result_writer.py     # JSONL output writer
│
├── data/
│   └── sample_austin.py     # real Travis parcel + 5 Austin permits (fixture)
│
├── scripts/                 # entry points (run from project root with -m)
│   ├── run_apn_match.py        # standalone APN-only evaluation
│   ├── run_address_match.py    # standalone address-only evaluation
│   ├── run_legal_match.py      # standalone legal-only evaluation
│   ├── run_geo_match.py        # standalone geo-only evaluation
│   ├── run_signal.py           # run ONE pipeline signal in isolation (inspection)
│   └── link_permits.py         # demo: Austin sample -> parcel via full pipeline
│
├── input/                   # raw data files (parcel.csv, permits.csv)
└── output/                  # generated reports (*_matches.xlsx, signal_comparison.xlsx)
```

---

## 5. How the per-record pipeline works (`orchestrator.py`)

### Step by step
1. **Input** — a `record` dict, e.g. a parsed permit:
   ```python
   {"record_id": "2010-040635 MP", "apn": "0143360206",
    "property_address": "10803 LOVE BIRD CV", "latitude": 30.369,
    "longitude": -97.863, "legal_description": "LOT 6 BLK G RIVER PLACE SEC 3",
    "subject_value": 6342, "state": "TX", "county": "TRAVIS"}
   ```

2. **Signal order** — signals run in priority order, strongest first:
   ```
   P (APN) → A (address) → B (geo) → D (owner) → C (legal) → E (recording) → F (value)
   ```

3. **Per signal**:
   - `has_required_input()` — skip if the record lacks that detail.
   - `run()` — match against the parcel index, return
     `{status, confidence, matched_parcels, flags, recommended_next_signal}`.

4. **Confidence aggregation** (`utils/confidence.py`) — after each signal, all
   results so far are combined with a **noisy-OR** model:
   ```
   combined = 1 − ∏ (1 − pᵢ)        # treats signals as independent evidence
   ```
   Plus a **corroboration boost** when ≥2 signals agree on the same APN. So one
   signal at 0.95 → 95; a second independent 0.80 → ~99; agreement nudges higher.

5. **Auto-accept** — once cumulative confidence ≥ `auto_accept` (90), the pipeline
   **stops escalating** (skips the remaining matchers) but always runs **F** as a
   final sanity check. This is why, on a record with a good APN, you'll see
   A/B/C/D/E marked `skipped (auto-accept reached)` — they weren't needed.

6. **Tier + output** — the final confidence maps to a tier:
   | Tier | Confidence | Action |
   |---|---|---|
   | A | ≥ 85 | auto-accept |
   | B | ≥ 65 | accept with light review |
   | C | ≥ 40 | manual review |
   | D | < 40 | unresolved |

   The result records `linked_parcel_apn` (set only when exactly one parcel
   matched), `matched_parcels`, `provided_details`, `signals_run`, and `flags`.

### What each signal does
- **P — parcel number** (`signal_p_apn.py`): canonicalizes the record's APN and
  looks it up in the assessor index. Exact hit → confidence 99. The primary key.
- **A — address** (`signal_a_address.py`): normalizes the address via
  `parcel_linkage.py` (expands `Rd→Road`, `CV→Cove`, detects ranges, extracts
  number/street/unit/city/state/zip), then matches street number + name.
  Confidence reflects how *complete* the address was (missing city/ZIP lowers it
  even on a correct match).
- **B — geo** (`signal_b_geo.py`): haversine distance to the nearest parcel;
  confidence scales inversely with distance (0 m ≈ 95, at the radius ≈ 50).
- **C — legal** (`signal_c_legal.py`): parses the legal description with
  `utils/legal.py` (see §6) and matches on subdivision + block (+ lot).
- **D — owner** (`signal_d_entity.py`): fuzzy-matches the owner/borrower name
  against the assessor owner-of-record (≥ 0.85 similarity).
- **E — recording** (`signal_e_recording.py`): matches an instrument number or
  book/page; also exposes the grantor + legal text so C/D can chain off it.
- **F — value** (`signal_f_value.py`): does **not** find parcels. It compares the
  record's value to the matched parcel's assessed value and flags an
  out-of-band ratio (possible wrong-parcel / cross-collateral). Runs last.

---

## 6. Legal-description matching (`utils/legal.py`)

Legal descriptions are the hardest detail because the **same parcel is written in
different token orders** across sources:

```
parcel form :  LOT 6 BLK G RIVER PLACE SEC 3      (lot first, subdivision last)
permit form :  RIVER PLACE PHS 3 BLK G LOT 6      (subdivision first, lot last)
```

A string compare fails. The solution: **parse each into order-independent
components**, then compare component-by-component.

- `parse_legal(text)` → `{lots, block, subdivision, subdivision_key, section,
  phase, unit, building, abstract, survey, acres, multi, scenario}`
- `parcel_components(row)` → builds the same shape from the parcel's **structured
  columns** (`LegalSubdivision`, `LegalBlock1`, `LegalLotNumber1`, …), only
  parsing free text when those are blank.
- `match_legal(a, b)` → `{scenario, score 0-100, matched fields}`.

### Scenario families it handles
| Scenario | Example | Match rule |
|---|---|---|
| **LOT_BLOCK_SUBDIV** | `LOT 6 BLK G RIVER PLACE SEC 3` | lot ∩, block =, subdivision ≈ |
| **LOT_SUBDIV** | `LOT 49 CARSON CREEK ADDN SEC 2` | lot ∩, subdivision ≈ |
| **CONDO_UNIT** | `UNT 115 BLD H SILVERADO CONDOMINIUMS` | unit =, building =, name ≈ |
| **ABSTRACT_SURVEY** | `ABS 340 SUR 16 HAMILTON S ACR 0.853` | abstract =, survey/name =, acres ± |
| **MULTI-parcel** | `LOT 1 & 2 CHANNINGS HOLLOW REPLAT` | lot set `{1,2}` — any overlap |
| **FREEFORM / metes** | `65 X 100 FT OLT 50 DIVISION A` | subdivision name only (weak) |

Lot tokens are normalized into a **set**: `16&17` → `{16,17}`, `15-16` →
`{15,16}`, `16A` → `{16A}`. Subdivision names are reduced to a comparison key by
dropping qualifiers (`ADDN`, `SEC`, `PHS`, `AMD`, `REPLAT`, …) so `RIVER PLACE
SEC 3` and `RIVER PLACE` align.

> This makes the goal — *"any new source with a legal description should match a
> parcel"* — a matter of calling `parse_legal()` then `match_legal()`, regardless
> of the source's format or token order.

---

## 7. Standalone signal evaluation (`scripts/run_*_match.py`)

Each script measures **one signal in isolation** over the whole permit file — no
orchestrator, no confidence aggregation — to reveal each signal's raw power.

Common engine (`utils/signal_eval.py`): load `parcel.csv` into an in-memory
index, **stream** `permits.csv` in 400k-row chunks (bounded memory), match with a
single signal, and write a 3-sheet workbook (**Matched Records**, **Unmatched
Records**, **Summary**) plus refresh `output/signal_comparison.xlsx`.

| Script | Signal | Index / method | Output |
|---|---|---|---|
| `run_apn_match.py` | APN | canonical-APN dict | `apn_matches.xlsx` |
| `run_address_match.py` | Address | (zip, street#) block + fuzzy street name | `address_matches.xlsx` |
| `run_legal_match.py` | Legal | (subdivision_key, lot) index + `match_legal` | `legal_matches.xlsx` |
| `run_geo_match.py` | Geo | metre-grid nearest within 50 m | `geo_matches.xlsx` |

The **Summary** reports the true full totals (total / matched / unmatched /
coverage % / runtime / average score); the detail sheets are capped at 100,000
rows (Excel's limit is ~1.05M). `legal_match` caches results per distinct legal
string, so the full 2.36M-row run completes in ~10 minutes.

---

## 8. Parsing raw data (`utils/parsers.py`, `utils/apn.py`, `parcel_linkage.py`)

- `parse_parcel(tokens)` / `parse_permit(tokens)` — turn a raw row into a clean
  dict, extracting fields **by content pattern** (robust to the ~280 mostly-blank
  columns in the assessor extract). E.g. APN = the 14-digit token, legal = the
  `LOT…BLK…` token, value = the figure that equals land + improvement.
- `parcel_linkage.normalize_address(raw)` — the address engine: expands
  abbreviations, detects ranges (`4821-4835`), extracts components, and scores
  how "clean" the input was (0-100).
- `utils/assessor.py` — the parcel "database". In-memory; `register_parcel()`
  loads real parcels, and it offers `find_by_apn` (canonical), `find_by_geo`,
  `find_by_owner`, `find_by_legal`.

---

## 9. Running it

All commands run from the project root.

```bash
# Per-record pipeline demo (loads the Austin sample, links each permit)
python -m scripts.link_permits

# Inspect ONE signal in isolation
python -m scripts.run_signal --signal P        # or A / B / C / D / E / F
python -m scripts.run_signal --all             # each signal, one by one
python -m scripts.run_signal --all --chain     # feed results forward (C/D/E/F see context)
python -m scripts.run_signal --signal C --record '{"legal_description":"LOT 6 BLK G RIVER PLACE SEC 3"}'

# Standalone single-signal evaluation over the full files (each ~10-15 min)
python -m scripts.run_apn_match
python -m scripts.run_address_match
python -m scripts.run_legal_match
python -m scripts.run_geo_match
# each refreshes output/signal_comparison.xlsx
```

---

## 10. Standalone signal coverage (full 2.36M permits → 447k parcels)

| Signal | Coverage | Matched | Avg score |
|---|---|---|---|
| APN | 85.1% | 2,008,815 | 100.0 |
| Address | 81.0% | 1,914,081 | 99.8 |
| Legal | 64.9% | 1,532,244 | 99.9 |
| Geo | *(run `run_geo_match`)* | — | — |

These are each signal's *independent* power before any aggregation. The near-100
average scores confirm matches are precise (legal uses an 85 threshold so lot +
subdivision must actually agree).

---

## 11. Design notes & known gaps

- **Offline, no AI** — hard requirement; there are no LLM calls anywhere in the
  data path.
- **Confidence ≠ correctness of the match alone** — it reflects certainty *given
  the data provided*. A correct street match with no city/ZIP scores ~50 on
  purpose.
- **Legal matching is unified** through `utils/legal.py`; `assessor.find_by_legal`
  and Signal C both use the normalized component model (subdivision_key + lot/
  block scoring), so they agree.
- **Canonical APN collapses sub-parcels** (the 4-digit suffix), so ~22k parcels
  share a 10-digit base; the index keeps the first. Condo/unit linkage may need
  the full APN.
