# Address + Owner Linkage Audit — Travis County (TABS source)

Senior-engineer audit of the multi-source `run_address_match.py` cascade.
Grounded in measured behavior (see the test outputs referenced inline).

**Current results (95,959 TABS permits):** address 4,685 (4.9%) · owner rescue
22,710 (23.7%) · unmatched 68,564 (71.5%).

---

## 0. Implement in THIS order (TL;DR)

| # | Change | Why | Risk if skipped | Effort |
|---|---|---|---|---|
| **1** | **Fix owner rescue** (drop `token_set`, require 2-token names, raise to 90) | The 23.7% rescue is inflated with false links | **Bad data shipped** | Low |
| **2** | **Highway normalization** (I-35/IH/FM/RR/SH) | Equivalent highway addresses don't match | Lost real matches | Low–Med |
| **3** | **Diagnostic categories** | Can't see *why* 71.5% fail | No visibility | Low |
| **4** | **City+Number+Name stage** | Recovers blank/bad-ZIP records | Lost matches | Med |
| **5** | **Keep threshold 88** (do NOT drop to 85) | 85 adds false positives, not true matches | Precision loss | — |

> Do #1 before anything else — it's the difference between a clean dataset and one
> seeded with wrong parcels.

---

## 1. Owner rescue audit — **CRITICAL**

### Problem
`best_match_owner` uses `max(token_sort_ratio, token_set_ratio)`. `token_set_ratio`
returns **100 when one name is a subset of the other**, so:

```
ROBERT PALMER vs ROBERT            -> token_sort 63, token_set 100  -> rescued (WRONG)
FARON FLOYD   vs FLOYD FAMILY TRUST-> token_sort 62, token_set 100  -> rescued (WRONG)
MARIA GARCIA  vs GARCIA            -> token_sort 67, token_set 100  -> rescued (WRONG)
```

Two compounding root causes:
1. **`token_set_ratio` inflates subsets** to 100.
2. **`clean_owner` over-strips** — `FLOYD FAMILY TRUST` → `FLOYD` (a single common
   surname), which then matches anyone named Floyd.
3. **Single-word blocking key** (`first word of cleaned owner`) plus a single-token
   parcel owner means a huge, low-information candidate set.

### Risk level: **HIGH** — these are silent wrong links contaminating downstream joins.

### Expected impact of fixing
The 22,710 rescues will drop substantially (likely to a few thousand *correct*
ones). That is the **point** — precision over a fake 23.7%.

### Safer owner-matching rules
- **Drop `token_set_ratio`.** Use `token_sort_ratio` only (handles name-order).
- **Require a full name on both sides:** ≥ 2 significant tokens each (kills
  `ROBERT`, `FLOYD`, `GARCIA` single-surname matches).
- **Require ≥ 2 shared tokens** (e.g. first + last) — a single shared surname is
  not enough evidence.
- **Raise threshold to 90.**
- **Don't over-strip** in `clean_owner` — keep enough to leave ≥2 tokens.

### Sample code
```python
def safe_owner_score(src_clean: str, cand_clean: str) -> int:
    """Conservative person-name match. 0 unless strong evidence."""
    a, b = src_clean.split(), cand_clean.split()
    # both sides must look like a real name (first + last at minimum)
    if len(a) < 2 or len(b) < 2:
        return 0
    shared = set(a) & set(b)
    # need at least two shared tokens (e.g. given + surname), not just a surname
    if len(shared) < 2:
        return 0
    # token_sort only — NEVER token_set (subset inflation)
    return int(fuzz.token_sort_ratio(src_clean, cand_clean))

# in best_match_owner: replace the score line with safe_owner_score(...)
# and set OWNER_THRESHOLD = 90
```
Validation: `ROBERT PALMER`/`ROBERT` → 0 (b has 1 token); `FARON FLOYD`/`FLOYD` →
0; `MARIA GARCIA`/`GARCIA` → 0; `JOHN A SMITH`/`SMITH JOHN A` → 100 (3 shared).

> Even better: only rescue by owner when the address *number* also matches the
> parcel (owner + same house number = strong). Pure owner-name rescue across the
> whole county is inherently low-precision.

---

## 2. Address normalization for highways — **HIGH**

### Problem
FM / RR / Interstate / State Highway forms don't canonicalize, so equivalent
addresses score 55–84 and miss:
```
I-35 SOUTH       vs INTERSTATE 35 SOUTH   -> 55
RANCH ROAD 620   vs RR 620                -> 60
FM 969 ROAD      vs FM RR 969             -> 80
STATE HIGHWAY 71 vs WEST HIGHWAY 71       -> 84
```

### Risk level: **LOW–MEDIUM** (over-merging different routes if directionals are
dropped carelessly — keep them).

### Expected impact
Recovers the FM/IH/SH bucket — the user's analysis shows "many failures involve FM
roads, highway, interstate naming." Likely a few thousand true matches.

### Sample code — add to `clean_address`
```python
def normalize_highway(addr: str) -> str:
    # Interstate: I35, I-35, IH 35, IH-35, INTERSTATE 35  -> INTERSTATE 35
    addr = re.sub(r"\bI[\s-]?H?[\s-]?(\d+)\b", r"INTERSTATE \1", addr)
    addr = re.sub(r"\bINTERSTATE\s+HIGHWAY\s+(\d+)\b", r"INTERSTATE \1", addr)
    # Ranch road / Ranch-to-Market: RR 620, R R 620, RM 620 -> RANCH ROAD 620
    addr = re.sub(r"\b(?:RANCH\s+ROAD|RANCH\s+TO\s+MARKET|R\s*M|R\s+R)\s+(\d+)\b",
                  r"RANCH ROAD \1", addr)
    addr = re.sub(r"\bRR\s+(\d+)\b", r"RANCH ROAD \1", addr)   # after FM RR handled
    # Farm-to-Market: 'FM RR 969', 'FM 969 ROAD', 'F M 969' -> FM 969
    addr = re.sub(r"\bF\s*M\s+(?:RR\s+)?(\d+)(?:\s+ROAD)?\b", r"FM \1", addr)
    # State Highway: SH 71, HWY 71, HIGHWAY 71, STATE HWY 71 -> STATE HIGHWAY 71
    addr = re.sub(r"\b(?:STATE\s+HIGHWAY|STATE\s+HWY|S\s*H|HIGHWAY|HWY)\s+(\d+)\b",
                  r"STATE HIGHWAY \1", addr)
    # US highway: US 183, US HWY 183, US HIGHWAY 183 -> US 183  (run BEFORE SH rule)
    addr = re.sub(r"\bUS\s+(?:HIGHWAY|HWY)\s+(\d+)\b", r"US \1", addr)
    return addr
# call inside clean_address(), before the whitespace collapse
```
> **Caveat — `STATE HIGHWAY 71` vs `WEST HIGHWAY 71`:** the `WEST` is a real
> directional and `STATE` is a type prefix; these may be different roadways. After
> the type rule both become `... STATE HIGHWAY 71` with/without `WEST`, so
> `token_set_ratio`/missing-directional handling decides it. Keep the directional
> and let the threshold judge — do **not** strip directionals to force this.

---

## 3. Threshold 88 vs 85 — **KEEP 88**

### Analysis
- Address matches today: **98% score 100, mean 99.55, only 74 in 88–90.** The
  matched set is essentially exact.
- The 80–87 band (3,665 records) is — per the earlier Travis mismatch study —
  **dominated by *different* streets at the same house number** (`5816 TAUNTE` vs
  `5816 MIRAMONTE`, `1905 E 21ST` vs `1905 W 41ST`).

### Estimate
- Lowering to 85 ≈ **+3,665 "matches", but most are false positives.**
- Expected precision drop: meaningful; expected *true* gain: small.

### Recommendation
**Keep 88.** Recover real matches through **normalization (#2)**, not threshold
lowering. If anything, the NUM_ONLY stage should stay at 95.

---

## 4. Production cascade design — **add City stage, keep order**

```
Stage 1  ZIP + Number + Street Name      (threshold 88)
Stage 2  City + Number + Street Name     (threshold 90, for blank/bad ZIP)   <-- NEW
Stage 3  Number + Street Name            (threshold 88)
Stage 4  Number Only                     (threshold 95, ideally only blank-ZIP)
Stage 5  Owner Rescue                    (safe_owner_score, threshold 90)     <-- HARDENED
```

- **City stage** recovers the blank-ZIP records (your C1 blank-ZIP bucket) without
  the cross-ZIP risk of Number-Only. Needs a `by_city_num` index:
  `(city_upper, number) -> [entries]`.
- **Owner rescue last and strict** (see #1). Consider gating it to require the
  street number to also match.

### Sample index addition
```python
by_city_num = defaultdict(list)
# in build_parcel_index, alongside the others:
city = s(rec.get("PropertyAddressCity",""))[:].upper()
if city and num:
    by_city_num[(city, num)].append(entry)
```

---

## 5. Diagnostic categories — **replace matched/unmatched**

Give every record a precise disposition so the 71.5% is explainable.

### Sample code
```python
def classify(p_num, p_name, zip5, owner_raw, best_score, match_method,
             n_candidates, owner_score, county_ok, name_threshold):
    if not p_name and not p_num:
        return "unmatched_blank_address"
    if not p_num:
        return "unmatched_missing_number"
    if not county_ok:
        return "unmatched_cross_county"
    if best_score >= name_threshold:
        return "matched"
    if n_candidates > 1 and best_score >= name_threshold - 5:
        return "unmatched_multiple_candidates"   # ambiguous near-miss
    if best_score > 0:
        return "unmatched_low_score"             # candidate found, too low
    if not owner_raw:
        return "unmatched_no_owner"
    if owner_score and owner_score < 90:
        return "unmatched_owner_low_score"
    return "unmatched_low_score"
```
Emit these in the report instead of just `unmatched` — then the next sprint is
data-driven (e.g. "X% are `unmatched_missing_number` → fix the parser").

---

## 6. Net expected outcome

| Metric | Now | After #1–#4 |
|---|---|---|
| Address matched | 4.9% | ~6–8% (highway + city recovery) |
| Owner rescued | 23.7% (inflated) | **~3–6% (correct)** |
| Precision of links | low (owner FPs) | **high** |
| Explainable failures | no | yes (7 categories) |

**The headline:** today's 28.6% "linked" is partly fictional. After the fixes you
get a smaller but **trustworthy** linked set, plus the diagnostics to grow it
deliberately. Ship **#1 (owner fix)** first.
```
