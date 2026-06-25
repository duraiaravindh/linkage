# Engineering Roadmap — Maximize Coverage at ≥95% Precision

**Goal:** for every permit, find the correct parcel — maximize coverage while
keeping precision ≥ 95%.

This roadmap is grounded in the **measured** diagnostics from the full 2,361,771
permits → 447,568 parcels (see [06_match_diagnostics.md](06_match_diagnostics.md),
[05_coverage_gap_analysis.md](05_coverage_gap_analysis.md)).

---

## 0. Executive summary — read this first

Three facts that govern everything below:

1. **Union coverage is already 93.3%** (matched by ≥1 signal). APN alone is 86.4%.
   So the realistic headroom is the **6.7% (158,281) that match nothing** plus
   precision hardening of the rescues.

2. **Per-signal gains are mostly redundant.** The four signals overlap heavily —
   most permits a tweak "recovers" for one signal are *already* in the union via
   another. So **improving a signal raises precision/robustness, not union
   coverage**, unless it reaches permits no signal currently matches.

3. **The dominant constraint is parcel-file completeness, not the algorithm.**
   "Parcel/subdivision absent from file" recurs across every method
   (APN 10.94%, Address-no-block 6.12%, Geo-no-parcel 8.64%, Legal-subdiv 16.91%).
   On permits whose parcel *is* in the file, matcher recall is ~100%.

**Implication for the goal:** the path to "every permit → correct parcel at ≥95%"
is **(a) a fusion/decision layer** that combines signals with corroboration (turns
86% APN into ~90–92% precision-safe), **(b) data acquisition** (complete parcel
file + geometry) for the absent set, and **(c) enrichment** (geocoding,
description mining) for the blank set. Pure matcher tuning is third priority.

---

## 1. Failure taxonomy

Every failure mode categorized, with measured share of all permits.

| Method | Failure mode | % | Category |
|---|---|---|---|
| APN | parcel absent (geo+account) | 10.94% | **Data Gap** |
| APN | blank TCAD ID | 2.67% | **Data Quality** |
| Address | street-name mismatch (≈61% different streets) | 11.49% | **Data Gap** (mostly) + **Recoverable** (~16%) |
| Address | no parcel at ZIP+number | 6.12% | **Data Gap** |
| Address | blank / unparseable address | 1.25% | **Data Quality** |
| Geo | blank coordinates | 13.20% | **Data Quality** (geocodable) |
| Geo | no parcel near coordinates | 8.64% | **Data Gap** |
| Geo | nearest parcel > 50 m | 5.88% | **Matcher Limitation** + **Recoverable** |
| Legal | subdivision not in parcels | 16.91% | **Data Gap** |
| Legal | blank legal | 10.33% | **Data Quality** |
| Legal | lot/block mismatch | 7.77% | **Matcher** (mostly correct rejection) |
| Legal | unparseable (metes/abstract) | 0.12% | **Matcher Limitation** |

**Category totals (note: overlapping across methods — a permit can be a data gap
for all four):** Data Gap dominates; Data Quality (blanks) is the next lever;
Matcher Limitation is small.

---

## 2. Coverage accounting — union vs signal (why ROI must be measured on union)

Measured incremental union (priority APN→Address→Legal→Geo):

| Add | Union | New permits |
|---|---|---|
| APN | 86.4%* | — |
| +Address | 91.7% | +156,526 |
| +Legal | 92.1% | +9,097 |
| +Geo | 93.3% | +29,052 |
| **Unmatched (none)** | **6.7%** | **158,281** |

\* with account fallback; the union figures above used the 85.06% APN index, so
union is ~93.3–93.5% with account included.

**Every improvement below is rated by UNION gain (new permits) AND signal/precision
value, separately.** A change that recovers 43k for the Address signal but whose
permits are already APN-matched is a **0% union gain / precision-positive** change.

---

## 3. The decision/fusion layer (the missing piece — highest ROI for the GOAL)

Today each signal is evaluated alone. To deliver "the correct parcel per permit at
≥95% precision," you need a **fusion rule** that (a) trusts APN, (b) accepts
multi-signal corroboration, (c) routes conflicts to review.

**Problem.** Single-signal rescue on the APN-missed set is not ≥95% precise
(measured: Address∩Geo agree only 62% on APN-missed). Accepting any single signal
there would drop precision.

**Root cause.** APN-missed permits are messy; one signal can resolve to a wrong
same-number/same-subdivision neighbor.

**Rule (precision-first):**
```
1. APN match (geo id or account)                      -> ACCEPT   (~100% precision)
2. else if >=2 of {Address, Geo, Legal} AGREE on the
   same parcel APN                                     -> ACCEPT   (corroborated)
3. else if exactly 1 signal matches AND it is Legal>=95
   or Geo<=15m (very high-confidence single)          -> ACCEPT
4. else                                                -> REVIEW
```

- **Coverage impact:** turns 86.4% auto-accept into ~90–92% precision-safe
  (APN + the corroborated slice of the 194,675 rescues).
- **Precision impact:** keeps ≥95% by construction (corroboration filter).
- **Difficulty:** Low–Medium. **Estimated gain:** +4–6% precision-safe coverage.
- **This is the #1 ROI item** because it directly serves the goal and needs no new data.

**Example code (fusion over the per-signal parcel APNs):**
```python
def fuse(apn_hit, addr_apn, geo_apn, geo_dist, legal_apn, legal_score):
    if apn_hit:
        return apn_hit, "apn", 1.00
    votes = [x for x in (addr_apn, geo_apn, legal_apn) if x]
    # corroboration: same parcel from >=2 independent signals
    from collections import Counter
    if votes:
        apn, k = Counter(votes).most_common(1)[0]
        if k >= 2:
            return apn, "corroborated", 0.97
    # high-confidence singletons
    if legal_apn and legal_score >= 95:
        return legal_apn, "legal_strong", 0.95
    if geo_apn and geo_dist is not None and geo_dist <= 15:
        return geo_apn, "geo_strong", 0.95
    return None, "review", 0.0
```
Build it as `scripts/run_fusion.py` reusing the per-signal APN-returning logic in
`scripts/run_precision_check.py`. Validate with the APN-gold method (below).

---

## 4. Per-method improvements

Each: Problem · Root cause · Coverage (union) · Precision · Difficulty · Gain ·
Steps · Code.

### 4A. ADDRESS

#### 4A.1 `token_set_ratio` scorer + `1/2` strip  ·  **DO THIS**
- **Problem:** street-name fuzzy (`token_sort_ratio ≥ 88`) misses `1/2`
  half-addresses, leading directionals, and missing-suffix variants.
- **Root cause:** `token_sort` penalizes extra/missing tokens; `token_set`
  ignores them.
- **Coverage (union):** ~0% (recovered permits are mostly already APN-matched).
- **Precision:** **+** (recovers true same-street cases; measured it does *not*
  falsely match `21ST`/`20TH` or `AVE F`/`AVE G` — their diff tokens are full words).
- **Difficulty:** Trivial. **Gain (signal):** +16% of mismatches (~43k); union ~+0.2%.
- **Steps:** swap scorer in `run_address_match.py` + strip a leading `1/2`; re-run;
  confirm precision via APN gold unchanged.
```python
def name_key(name):
    return " ".join(t for t in name.split() if t != "1/2")
best = max(fuzz.token_set_ratio(name_key(pname), name_key(c)) for c in cands)
matched = best >= 88
```

#### 4A.2 Directionals & suffix normalization
- **Problem:** `N`↔`NORTH`, `ST`↔`STREET`, suffix variants.
- **Root cause:** `normalize_address` expands some but not all forms.
- **Coverage:** ~0% union (overlaps APN); **Precision +**.
- **Difficulty:** Low. **Gain:** small (measured: pure directional drops are only
  1.9% of mismatches — already mostly handled).
- **Steps:** extend the abbreviation maps in `parcel_linkage.py`
  (`DIRECTIONALS`, `STREET_TYPES`); add `SAINT`↔`ST` care (disambiguate from
  `STREET`).

#### 4A.3 Saint vs St
- **Problem:** `ST EDWARDS` (Saint) vs `EDWARDS ST` (Street) collide.
- **Root cause:** `ST` is ambiguous (saint prefix vs street suffix).
- **Fix:** treat leading `ST `→`SAINT`, trailing `ST`→`STREET`. **Difficulty:** Low.
  **Gain:** ~1.9k tokens in sample. **Precision +** (prevents the collision).

#### 4A.4 Highway / frontage normalization
- **Problem:** `IH 35 SVRD NB` vs `INTERSTATE 35` — huge formatting gap
  (`SVRD`/`IH`/`NB`/`SB`/`FM`/`INTERSTATE` are top mismatch tokens, ~35k combined).
- **Root cause:** highway addresses use a different naming system; frontage roads
  (service roads, directional lanes) don't map to a single parcel cleanly.
- **Coverage:** modest union potential (these permits often lack APN too).
- **Precision:** **risk** — frontage roads span many parcels.
- **Difficulty:** High. **Gain:** uncertain. **Recommendation:** dedicated highway
  normalizer (`IH→INTERSTATE`, drop `SVRD/NB/SB/WB/EB`), but require geo
  corroboration before accepting (precision guard).

#### 4A.5 Unit/Suite handling
- **Problem:** unit clutter (`STE 200`, `# 4`) leaks into the street name and
  blocks/blurs matches; condos map many permits to one base parcel.
- **Fix:** `normalize_address` already extracts units — ensure they're stripped
  from the blocking key (they are). For condos, link to base parcel + carry unit
  for sub-parcel resolution. **Difficulty:** Low. **Precision +**.

#### 4A.6 ZIP-less fallback block  ·  **union-positive**
- **Problem:** blank/garbled ZIP (1.25% blank addr + bad-ZIP) can't block.
- **Root cause:** blocking key is `(ZIP, number)`.
- **Coverage (union):** **+** small but real — these are often APN-missed too.
- **Precision:** neutral if you keep the `≥88` name check + add city filter.
- **Difficulty:** Medium. **Gain:** ~1–2% of address misses.
- **Steps:** add a second index `(city, number) -> [name, apn]`; on blank ZIP,
  block by city+number and require name `≥ 92` (tighter, since the block is larger).

#### 4A.7 Better blocking — street-name key
- **Problem:** `(ZIP, number)` blocks pull same-number parcels on *other* streets;
  the fuzzy then picks wrong neighbors (the 61% <60 mismatches).
- **Fix:** block by `(ZIP, number, street_name_key)` where `street_name_key` is the
  normalized core (no directional/suffix). Eliminates wrong-street candidates →
  the "mismatch" bucket cleanly splits into match vs **true-absent**.
- **Coverage:** ~0% union, but **diagnostically clean + precision +**. **Difficulty:** Low.

### 4B. GEO

#### 4B.1 Geocode blank coordinates  ·  **union-positive, high value**
- **Problem:** 13.2% of permits have no coordinates → geo can't fire.
- **Root cause:** missing lat/lon in the source.
- **Coverage (union):** **+** only for permits that are *also* APN- and
  address-missed (subset of the 6.7% none-bucket) — estimate **+1–2% union**.
- **Precision:** depends on geocoder; rooftop geocode + point-in-polygon ≈ high.
- **Difficulty:** Medium (offline geocoder or local centerline/parcel-address table).
- **Steps:** build an offline geocoder from the parcel address index itself
  (you already have `(ZIP, number) -> parcel centroid`); for a blank-coord permit,
  look up its address → borrow the parcel centroid → run geo. (This effectively
  becomes address matching, so pair with PIP for independence.)

#### 4B.2 Point-in-polygon instead of centroid radius  ·  **precision + recall**
- **Problem:** 50 m radius misses large lots and over-reaches on small urban lots
  (the 5.88% `>50 m`).
- **Root cause:** centroid distance ≠ containment.
- **Coverage (union):** small (+ part of 5.88%, mostly already covered).
- **Precision:** **++** (containment is unambiguous).
- **Difficulty:** Medium — needs a **parcel geometry shapefile** (not in current
  ATTOM CSV).
- **Steps:** load parcel polygons (GeoPandas / shapely STRtree), test
  `polygon.contains(permit_point)`; fall back to nearest-centroid only if no
  polygon contains it.
```python
from shapely.geometry import Point
from shapely.strtree import STRtree
tree = STRtree(parcel_polys)                 # spatial index
hit = [p for p in tree.query(Point(lon, lat)) if p.contains(Point(lon, lat))]
```

#### 4B.3 Dynamic radius
- **Problem:** one radius doesn't fit urban + rural.
- **Fix:** radius by land-use/density (urban 25 m, suburban 60 m, rural 150 m).
- **Coverage:** part of the 5.88%. **Precision:** neutral if PIP-first.
  **Difficulty:** Low (after PIP, mostly moot).

#### 4B.4 Spatial indexing
- Already done (50 m grid hash, numpy). Upgrade to **STRtree** when you move to
  polygons. **Difficulty:** Low.

### 4C. LEGAL

#### 4C.1 Condo `(subdivision_key, unit)` index
- **Problem:** condo/unit permits fall back to scanning the subdivision bucket;
  some land in the 7.77% lot/block-mismatch bucket.
- **Root cause:** no unit-level index; condos have no lot/block.
- **Coverage (union):** small (~0% — condos usually have APN). **Precision +**, speed +.
- **Difficulty:** Low. **Steps:** add `by_unit[(subdivision_key, unit)]` and a
  CONDO scoring branch keyed on unit+building.

#### 4C.2 Abstract/survey matching
- **Problem:** rural ABS/SUR formats are weak.
- **Fix:** index parcels by `(abstract_no, survey_name)`; match on abstract# +
  surveyor + acreage tolerance. **Coverage:** small. **Difficulty:** Medium.

#### 4C.3 Metes-and-bounds
- **Problem:** unparseable freeform (0.12%).
- **Reality:** metes/bounds can't be matched textually — needs the recorded plat /
  geometry. **Recommendation:** route to geo/PIP, don't try to parse. **Difficulty:** N/A.

#### 4C.4 Subdivision normalization & lot/block extraction
- Already strong (roman numerals, number words, qualifier stripping). Incremental:
  add an **alias table** for subdivision name variants (e.g. `ENFIELD` ↔
  `ENFIELD A`). **Difficulty:** Low. **Precision +**.

### 4D. APN

#### 4D.1 Historical / previous APN crosswalk  ·  **union-positive**
- **Problem:** 7.89% "parcel absent (geo id)" — some are **re-platted** parcels
  whose APN changed.
- **Root cause:** permit carries an old APN; parcel now has a new one.
- **Fix:** index parcel `ParcelNumberPrevious` (and any prior-id columns) and match
  permit TCAD against them too.
- **Coverage (union):** **+** part of the 7.89% (estimate +0.5–1.5%, needs measure).
- **Precision:** ~100% (exact). **Difficulty:** Low. **Strong ROI if the column is
  populated** — verify first.

#### 4D.2 Parcel split/merge handling
- **Problem:** one old parcel → several new (split) or several → one (merge);
  permit APN maps to none/many.
- **Fix:** if a crosswalk table exists, map old→new(s); for splits, emit multiple
  candidates and disambiguate by address/geo. **Difficulty:** High (needs TCAD
  split/merge history). **Coverage:** part of the absent set.

#### 4D.3 Condo APN handling
- **Problem:** canonical 10-digit base collapses condo sub-parcels (units share a
  base) — ~22k parcels share a base.
- **Fix:** keep the **full 14-digit** APN; when a permit carries the full sub-APN,
  match exactly; else resolve unit via legal/address.
- **Coverage:** ~0% union; **Precision +** (correct unit). **Difficulty:** Low.

#### 4D.4 Alternate identifiers
- Already added the **account number** path (+1.33%, done). Also try
  `ParcelNumberAlternate` variants / `ParcelMapBook+Page`. **Difficulty:** Low.

---

## 5. Prioritized roadmap (ranked by ROI toward the goal)

ROI = (coverage-or-precision value toward "every permit at ≥95%") ÷ effort.

| # | Improvement | Type | Union gain | Precision | Effort | Priority |
|---|---|---|---|---|---|---|
| 1 | **Fusion / decision layer** (§3) | precision-safe coverage | +4–6%* | keeps ≥95% | Low–Med | **P0** |
| 2 | **Complete parcel file** (data) | union | **+3–5%** | ~100% | Procurement | **P0** |
| 3 | **Historical/previous APN crosswalk** (§4D.1) | union | +0.5–1.5% | ~100% | Low | **P1** |
| 4 | **ZIP-less fallback block** (§4A.6) | union | +0.5–1% | neutral | Med | **P1** |
| 5 | **Geocode blank coords** (§4B.1) | union | +1–2% | high w/ PIP | Med | **P1** |
| 6 | **Description-field mining** (address/legal from free text) | union | +1–3% | needs guard | Med | **P1** |
| 7 | **token_set_ratio + 1/2 strip** (§4A.1) | precision/redundancy | ~+0.2% | + | Trivial | **P1** |
| 8 | **Point-in-polygon geo** (§4B.2) | precision | small | ++ | Med (needs geometry) | **P2** |
| 9 | Condo (subdiv,unit) + full-APN (§4C.1, §4D.3) | precision | ~0% | + | Low | **P2** |
| 10 | Highway/frontage normalization (§4A.4) | union/precision | uncertain | risk | High | **P3** |
| 11 | Abstract/survey + alias tables (§4C.2/4) | precision | small | + | Med | **P3** |

\* precision-safe coverage (auto-accept), not union.

**Realistic targets:**
- With **P0 only** (fusion + complete parcel file): ~**95–96% precision-safe
  coverage**, ≥95% precision.
- Add **P1**: ~**97%**, remainder to review.
- The last ~2–3% (true metes/bounds, no-data permits) is a **manual-review /
  enrichment** tail — not economically matchable automatically.

---

## 6. Diagnostic & validation scripts

**Already built (reuse):**
- `scripts/run_match_diagnostics.py` — per-method match/no-match reasons + counts.
- `scripts/run_precision_check.py` — precision vs APN gold + pairwise agreement.
- `scripts/run_coverage_matrix.py` — union / incremental / 16-way combinations.
- `scripts/analyze_address_mismatch.py` — mismatch pattern mining.

**To build:**
- `scripts/run_fusion.py` — apply §3 rule, output accept/review + confidence.
- `scripts/analyze_none_bucket.py` — characterize the 158,281 match-nothing permits
  (how many have a valid key→absent parcel vs all-blank) to firm up P2/P6 gains.
- `scripts/check_parcel_completeness.py` — what filter produced parcel.csv
  (property-type / value / area distribution vs a reference count).

**Example — none-bucket characterization (firms up the union-gain estimates):**
```python
# For permits matched by NO signal, bucket by which fields they *had*:
#   had_valid_apn_absent / had_address_absent / had_coords_absent / all_blank
# -> tells you how much a complete parcel file vs enrichment would each recover.
```

---

## 7. Validation metrics (definition of done for ≥95%)

| Metric | Definition | Target |
|---|---|---|
| **Auto-accept precision** | of fusion-accepted, % correct (APN-gold proxy + manual sample) | **≥ 95%** |
| **Auto-accept coverage** | fusion-accepted / all permits | maximize |
| **Review rate** | routed to manual | minimize |
| **Per-signal precision vs APN** | same-parcel where both fired | track (Addr 96.3, Geo 96.6, Legal 93.8 today) |
| **Corroboration precision** | of ≥2-signal-agree on APN-missed, % correct (manual sample of N=500) | **≥ 95%** |

**Validation protocol:**
1. **APN-gold:** measure precision on permits where APN + signal both fire (done).
2. **Manual audit:** sample 500 fusion-accepted APN-missed permits; hand-verify
   against the county GIS viewer; require ≥ 95% correct before enabling that tier.
3. **Regression:** after any matcher change, re-run `run_precision_check` and
   confirm per-signal precision does not drop.

---

## 8. The one-paragraph answer

You will not reach 100% automatically: ~6.7% of permits reference parcels not in
your data or carry no usable identifier. The highest-ROI work is **not** more fuzzy
tuning — it's **(1) a corroboration-based fusion layer** to convert today's 86%
APN into ~92% precision-safe coverage at ≥95% precision, and **(2) acquiring a
complete parcel file (+ previous-APN crosswalk + parcel geometry)** to shrink the
"absent" gap that limits every signal. Matcher refinements (token_set, PIP, condo,
highway) are real but mostly improve **precision and redundancy**, not union
coverage — schedule them after the fusion layer and data acquisition.
