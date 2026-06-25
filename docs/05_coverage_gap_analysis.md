# Coverage Gap Analysis — Why Not 100%?

This document explains, with measured metrics, **why permit→parcel coverage is not
100%**, separates *data* problems from *matcher* problems, and gives a prioritized
roadmap to close the gap.

**Dataset:** 2,361,771 Austin permits → 447,568 Travis (ATTOM) parcels (425,071
unique canonical APNs).

---

## 1. The headline numbers

| Metric | Value |
|---|---|
| Permits matched by **APN** | 2,008,815 (**85.06%**) |
| Permits matched by **any** signal (union) | 2,203,490 (**93.30%**) |
| Permits matched by **no** signal | 158,281 (**6.70%**) |

So two gaps to explain: the **15% APN gap** and the **6.7% match-nothing gap**.

---

## 2. The core insight: two different denominators

Coverage depends on what you divide by.

| Denominator | Coverage | Meaning |
|---|---|---|
| **All permits** | 85% (APN) / 93% (union) | End-to-end reach — limited by *data completeness* |
| **Permits whose parcel is in the file** | **~100%** | Matcher *recall* — the algorithm itself |

**A permit can only match if its parcel exists in `parcel.csv`.** When the parcel
is absent, *no* signal can succeed — that's a data gap, not a matcher failure.
Measured: of permits carrying a valid 10-digit key, **91.5%** have their parcel in
the file, and **100% of those match**. The matcher is not the bottleneck.

---

## 3. Why APN misses 15% — exact breakdown

APN is exact, so its 352,956 misses have unambiguous causes:

| Reason | Permits | % of all | Recoverable? |
|---|---|---|---|
| **Parcel not in `parcel.csv`** | 186,323 | **7.89%** | Only with a complete parcel file |
| **Malformed TCAD ID (<10 digits)** | 103,513 | **4.38%** | Likely yes — see §6.2 |
| **Blank TCAD ID** | 63,120 | **2.67%** | Only via address/geo/legal |

### 3a. Parcel not in the file (7.89%) — the biggest single cause
These permits carry a valid 10-digit `TCAD ID`, but that parcel **isn't in the
extract**. This strongly implies `parcel.csv` is a **filtered subset** of all
Travis parcels (e.g. by property type, value band, or area). This is almost
certainly the "parcels have higher value / permits lower value" effect — the
parcel set may exclude lower-value or non-residential parcels that permits cover.

### 3b. Malformed TCAD (<10 digits, 4.38%) — actually account numbers
These are **6-digit**, matching the parcel **account number** (`ParcelNumberRaw` /
`ParcelAccountNumber`, e.g. `365191`), *not* the 14-digit geo ID. **Tested:**
matching short permit IDs against the account column recovers **31,522 permits**
(see §6.2). The remaining ~72,000 short-key permits reference accounts that are
**also absent** from `parcel.csv` — i.e. they collapse into the same
"parcel not in file" problem as §3a.

### 3c. Blank TCAD (2.67%)
No key at all. Only rescuable by another signal (address/geo/legal).

---

## 4. Why each signal individually misses

| Signal | Coverage | Top reasons it isn't higher |
|---|---|---|
| **APN** (85.1%) | exact | parcel absent (7.9%), malformed key (4.4%), blank key (2.7%) |
| **Address** (81.0%) | block + fuzzy | blank/garbled `Original Zip` (blocking key fails); messy permit addresses (`...C .00000`); unit/range clutter; new construction not in extract; parcel absent |
| **Geo** (72.3%) | 50 m nearest | **~15% blank coordinates**; rooftop-vs-parcel-centroid offset > 50 m; dense multi-unit sites pick the wrong neighbour; parcel absent |
| **Legal** (64.9%) | parsed components | **~13% blank legal text**; abstract/survey & metes-and-bounds formats are inherently weak; condo fallback scans the bucket; parcel absent |

Each signal's precision (on the APN-present subset) is high — Address 96.3%, Geo
96.6%, Legal 93.8% — so the misses are **recall** gaps (missing/garbled input or
absent parcel), not wrong matches.

---

## 5. Why 6.70% (158,281) match NOTHING

These permits fail **all four** signals simultaneously, i.e. they have:
**blank/invalid TCAD ID** AND **un-blockable address** (bad ZIP or street #) AND
**blank/un-parseable legal** AND **no coordinates** — all at once. They are the
genuine manual-review / data-enrichment backlog.

> Note: a permit whose APN is *absent* (§3a) can still be **union-matched** if its
> address or coordinates resolve to a parcel in the file. That can be the correct
> property under a changed APN — or a neighbouring parcel (a precision risk on the
> rescue set, which is **unmeasured** because there is no ground truth there).

---

## 6. How to improve — prioritized by expected recovery

### 6.1 Get a complete parcel file  ·  up to **+7.9%**
The single biggest lever. If `parcel.csv` is filtered, obtaining the full Travis
parcel set directly recovers the 186,323 "parcel absent" permits. **Verify** by
checking what filter produced the current extract (property type? value floor?).

### 6.2 Match short TCAD IDs against the account number  ·  **+1.33% (measured)**
Add a second APN path: for permit `TCAD ID` with <10 digits (these are 6-digit
account numbers), match against the parcel `ParcelNumberRaw` / `ParcelAccountNumber`
column. **Tested over the full file: recovers 31,522 permits** at ~100% precision
(exact account match), lifting APN-key coverage from 85.06% → **86.39%**. The other
~72k short-key permits reference accounts not in the file (data gap, not fixable
here). Cheap, high-precision win — recommend implementing in `run_apn_match`.

### 6.3 ZIP-less address fallback  ·  recovers blank-ZIP address cases
Block on (street-number + fuzzy street-name within city) when `Original Zip` is
blank/garbled, instead of dropping the permit.

### 6.4 Geocode blank-coordinate permits  ·  enables geo on ~15%
Derive lat/lon from the permit address (offline geocoder / local street centerline
table) so the geo signal can fire.

### 6.5 Mine the free-text Description field  ·  attacks the 6.7% dead zone
Many "match-nothing" permits have an address or legal buried in `Description`.
Parse it as a last-resort source before sending to manual review.

### 6.6 Normalize keys & addresses
Left-pad/clean malformed TCAD IDs; strip unit/suite/range noise from addresses
before blocking.

---

## 7. What is NOT the problem (myth-busting)

- **Value mismatch is irrelevant.** No matcher uses the value field — permit job
  cost vs parcel market value is never compared. It cannot cause a coverage gap.
- **The matcher is not under-performing.** On resolvable permits it achieves
  ~100% recall; the gap is data completeness and input quality.

---

## 8. Summary table

| Bucket | Permits | % | Lever |
|---|---|---|---|
| Matched (APN, 10-digit geo) | 2,008,815 | 85.06% | — |
| **Recovered by account # (tested)** | **31,522** | **1.33%** | ✅ **implement account match → 86.39%** |
| Rescued by Address/Geo/Legal | 194,675 | 8.24% | already captured (union 93.3%) |
| Parcel absent from file (incl. ~72k short keys) | ~258,314 | ~10.9% | **complete parcel file** |
| Blank key | 63,120 | 2.67% | address/geo/legal + Description mining |
| Match nothing (all signals) | 158,281 | 6.70% | enrichment + manual review |

*(Buckets overlap: union rescues draw from the absent/malformed/blank sets, which
is why union 93.3% > APN 85.1%.)*

**Bottom line:** coverage is ~100% on permits whose parcel is in the data. The
shortfall is dominated by an **incomplete parcel file (7.9%)** and **permit key
quality (7%)** — both fixable with data, not algorithm changes.
