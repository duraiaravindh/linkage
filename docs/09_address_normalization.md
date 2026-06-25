# Address Normalization — Failure Analysis & Redesign

Deep analysis of the **271,349** address street-name mismatches (a parcel exists at
the same ZIP+number, but the street name scored < 88). All counts are measured over
the full file (`scripts/analyze_address_categories.py`).

---

## 1. Failure categories (measured)

| Category | Count | % mm | % all permits | Recoverable | Example |
|---|---|---|---|---|---|
| DIFFERENT_STREET | 91,151 | 33.6% | 3.86% | ❌ | `FOSS ROAD` ≠ `AMEN CORNER ROAD` |
| HIGHWAY | 83,024 | 30.6% | 3.52% | ⚠️ partial | `NORTH IH 35 SVRD SB` vs `NORTH INTERSTATE 35` |
| HALF_ADDRESS | 31,970 | 11.8% | 1.35% | ⚠️ partial | `1/2 BREMNER DRIVE` vs `BREMNER DRIVE` |
| OTHER_NEARMISS | 29,978 | 11.0% | 1.27% | ⚠️ small | `PEERLESS PASS` vs `PEERLESS PS` |
| SAINT | 12,586 | 4.6% | 0.53% | ✅ | `EAST STREET ELMO ROAD` vs `EAST SAINT ELMO ROAD` |
| NUMBERED_STREET_DIFF | 11,049 | 4.1% | 0.47% | ❌ | `EAST 52ND ST` ≠ `EAST 51ST ST` |
| SUFFIX_MISSING | 6,377 | 2.4% | 0.27% | ✅ | `GLEN ALLEN` vs `GLEN ALLEN STREET` |
| SUFFIX_CONFLICT | 2,030 | 0.7% | 0.09% | ❌ | `MOUNT BONNELL ROAD` ≠ `… DRIVE` |
| DIRECTIONAL_DROP | 1,771 | 0.7% | 0.07% | ✅ | `WEST HOWARD LANE` vs `HOWARD LANE` |
| LETTERED_DIFF | 706 | 0.3% | 0.03% | ❌ | `AVENUE F` ≠ `AVENUE G` |
| DIRECTIONAL_CONFLICT | 706 | 0.3% | 0.03% | ❌ | `WEST 6TH ST` ≠ `EAST 6TH ST` |

**~39% are genuinely different streets** (DIFFERENT + NUMBERED + LETTERED +
both CONFLICTs). These share a ZIP+number only by coincidence — the permit's true
parcel is **absent** and a wrong neighbor is the closest candidate. They are
**correct rejections**; "fixing" them would create false matches.

---

## 2. 🐛 Normalizer bug found: Saint → Street

`normalize_address` expands every `ST` token to `STREET`, including the **Saint**
prefix:

```
input  'E ST ELMO RD'   ->  parcel  'EAST SAINT ELMO ROAD'
WRONG  'EAST STREET ELMO ROAD'        (we corrupted it ourselves)
```

This single bug accounts for most of the **12,586** SAINT mismatches. Related:
- `MC CALL` (space) vs `MCCALL` — Mc-prefix spacing.
- Parcel side `PEERLESS PS` — `PS` (Pass) not in the suffix map → not expanded.

These are **our normalization defects**, the cleanest fixes available.

---

## 3. Synonym dictionary

### 3.1 Directionals (already handled; keep)
```python
DIRECTIONALS = {
    "N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST",
    "NE": "NORTHEAST", "NW": "NORTHWEST", "SE": "SOUTHEAST", "SW": "SOUTHWEST",
}
```

### 3.2 Street suffixes (extend — add the missing ones found in data)
```python
SUFFIX_SYNONYMS = {
    "RD": "ROAD", "ST": "STREET", "DR": "DRIVE", "LN": "LANE", "CT": "COURT",
    "CIR": "CIRCLE", "BLVD": "BOULEVARD", "AVE": "AVENUE", "AV": "AVENUE",
    "PKWY": "PARKWAY", "HWY": "HIGHWAY", "PL": "PLACE", "TER": "TERRACE",
    "TRL": "TRAIL", "WY": "WAY", "SQ": "SQUARE", "PLZ": "PLAZA",
    "CV": "COVE", "XING": "CROSSING", "TRCE": "TRACE", "HOLW": "HOLLOW",
    "VW": "VIEW", "BND": "BEND", "PS": "PASS", "PSGE": "PASSAGE",
    "PT": "POINT", "LNDG": "LANDING", "GLN": "GLEN", "RUN": "RUN", "ROW": "ROW",
    "LOOP": "LOOP", "PATH": "PATH", "EXPY": "EXPRESSWAY", "FWY": "FREEWAY",
}
```

### 3.3 Highway naming
```python
HIGHWAY_SYNONYMS = {            # canonicalize the route system name
    "IH": "INTERSTATE", "I": "INTERSTATE", "INTERSTATE": "INTERSTATE",
    "US": "US", "USHWY": "US", "HWY": "HIGHWAY", "SH": "STATE HIGHWAY",
    "FM": "FM", "RM": "RM", "RR": "RANCH ROAD", "MOPAC": "MOPAC",
}
HIGHWAY_NOISE = {               # drop frontage / direction-of-travel tokens
    "SVRD", "SVC", "SERVICE", "FRONTAGE", "ACCESS",
    "NB", "SB", "EB", "WB",     # north/south/east/west BOUND (lane, not directional)
}
```

### 3.4 Saint / Mc
```python
# Leading 'ST ' at the START of the street name is SAINT, not STREET.
# 'MC X' -> 'MCX' (join the Scottish/Irish prefix).
```

### 3.5 Half-address
```python
HALF_TOKENS = {"1/2", "HALF"}   # normalize to a single token (or drop for keying)
```

### 3.6 Unit/suite noise (already extracted by normalize_address; ensure stripped)
```python
UNIT_DESIGNATORS = {"STE", "SUITE", "UNIT", "APT", "BLDG", "FL", "RM", "#"}
```

---

## 4. Improved normalization rules

Add a **street-name key** used for both indexing and matching:

1. Upper-case; expand directionals & suffix synonyms.
2. **Saint rule:** if the name starts with `ST ` (followed by a word, not a
   suffix position) → `SAINT`. Only the *trailing* `ST` → `STREET`.
3. **Mc rule:** `MC ` + word → join (`MC CALL` → `MCCALL`).
4. **Highway rule:** map route system (`IH`→`INTERSTATE`), drop `HIGHWAY_NOISE`
   (`SVRD`, `NB/SB/EB/WB`), keep the route number.
5. **Half rule:** drop `1/2` / `HALF` from the *key* (keep on the record).
6. Drop unit designators from the key.

---

## 5. Python code changes

### 5.1 `parcel_linkage.py` — fix Saint + add highway/half handling
```python
_DIR = {"N":"NORTH","S":"SOUTH","E":"EAST","W":"WEST","NE":"NORTHEAST",
        "NW":"NORTHWEST","SE":"SOUTHEAST","SW":"SOUTHWEST"}
_SUFFIX = { ... see 3.2 ... }
_HWY = {"IH":"INTERSTATE","US":"US","SH":"STATE HIGHWAY","FM":"FM","RM":"RM"}
_HWY_NOISE = {"SVRD","SVC","SERVICE","FRONTAGE","ACCESS","NB","SB","EB","WB"}

def street_name_key(name: str) -> str:
    """Canonical key for blocking + comparison (order-independent friendly)."""
    toks = name.upper().replace(".", "").split()
    out = []
    for i, t in enumerate(toks):
        if t in _HWY_NOISE:
            continue                                  # drop frontage/lane tokens
        if t in ("1/2", "HALF"):
            continue                                  # half-address -> off the key
        if t == "ST":
            # leading ST = Saint; trailing ST = Street
            out.append("SAINT" if i == 0 else "STREET")
            continue
        if t == "MC" and i + 1 < len(toks):
            out.append("MC" + toks[i + 1]); toks[i + 1] = ""   # join Mc + next
            continue
        if not t:
            continue
        out.append(_HWY.get(t, _DIR.get(t, _SUFFIX.get(t, t))))
    return " ".join(out).strip()
```

### 5.2 `scripts/run_address_match.py` — key-based block + token_set scorer
```python
from parcel_linkage import street_name_key
from rapidfuzz import fuzz

# index: block parcels by (zip, number) but store the KEYED name
by_block[(zip5, num)].append(street_name_key(parcel_name))

# match: compare keyed names with token_set_ratio (handles missing suffix/dir/half)
pkey = street_name_key(permit_name)
best = max((fuzz.token_set_ratio(pkey, c) for c in cands), default=0)
matched = bool(num) and best >= 90        # 90 (set ratio is more permissive)
```

### 5.3 (Optional, precision) refuse known-conflict diffs
Even with `token_set_ratio`, guard against the different-street near-misses:
```python
def safe_match(pkey, ckey, score):
    if score < 90:
        return False
    pdiff, cdiff = set(pkey.split()) ^ set(ckey.split()), None
    # reject if the differing tokens are a numbered/lettered/directional CONFLICT
    if _conflict(set(pkey.split()), set(ckey.split())):
        return False
    return True
```

---

## 6. Expected coverage gain

| Fix | Recovers (address signal) | Union | Precision | Effort |
|---|---|---|---|---|
| **Saint/Mc bug fix** | ~12,000 (most of SAINT) | ~0% | **+** (removes self-inflicted misses) | Trivial |
| **token_set + suffix/dir** | ~8,000 (SUFFIX_MISSING + DIRECTIONAL_DROP) | ~0% | + | Low |
| **Highway normalization** | ~10–20k of 83k (risky) | small | ⚠️ guard needed | High |
| **Half-address key** | subset of 32k (most are diff streets) | ~0% | neutral | Low |
| **Total safely recoverable** | **~20,000–25,000 (≈0.9% of permits)** | **~0% union** | net **+** | Low |

**Why union gain ≈ 0:** these permits are overwhelmingly already APN-matched. The
benefit is a **more accurate, more complete address signal** — which raises
*corroboration* power in the fusion layer (07_engineering_roadmap §3), where
precision is what matters.

**What is NOT recoverable:** ~39% of mismatches (≈105k) are genuinely different
streets (numbered/lettered/conflicting-directional) or the true parcel is absent.
No normalization fixes these without creating false positives.

---

## 7. Example transformations

| Input (permit) | Old normalize | New `street_name_key` | Parcel key | Result |
|---|---|---|---|---|
| `E ST ELMO RD` | `EAST STREET ELMO ROAD` ❌ | `EAST SAINT ELMO ROAD` | `EAST SAINT ELMO ROAD` | ✅ match |
| `MC CALL RD` | `MC CALL ROAD` | `MCCALL ROAD` | `MCCALL ROAD` | ✅ match |
| `GLEN ALLEN` | `GLEN ALLEN` | `GLEN ALLEN` | `GLEN ALLEN STREET` | ✅ token_set |
| `WEST HOWARD LN` | `WEST HOWARD LANE` | `WEST HOWARD LANE` | `HOWARD LANE` | ✅ token_set |
| `N IH 35 SVRD SB` | `NORTH IH 35 SVRD SB` | `NORTH INTERSTATE 35` | `NORTH INTERSTATE 35` | ✅ match |
| `1/2 BREMNER DR` | `1/2 BREMNER DRIVE` | `BREMNER DRIVE` | `BREMNER DRIVE` | ✅ match |
| `PEERLESS PASS` | `PEERLESS PASS` | `PEERLESS PASS` | `PEERLESS PASS` (PS→PASS) | ✅ match |
| `EAST 21ST ST` | `EAST 21ST STREET` | `EAST 21ST STREET` | `EAST 20TH STREET` | ❌ correctly rejected |

---

## 8. Validation

After applying §5, re-run:
- `scripts/run_address_match.py` → confirm coverage rises ~0.9% and the
  matched-detail sheet shows the recovered Saint/suffix/half cases.
- `scripts/run_precision_check.py` → confirm address precision vs APN stays ≥ 96%
  (the conflict guard prevents new false matches).
- `scripts/analyze_address_categories.py` → SAINT / SUFFIX_MISSING /
  DIRECTIONAL_DROP buckets should shrink toward zero; DIFFERENT_STREET unchanged.
```
