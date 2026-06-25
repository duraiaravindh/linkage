# Universal Permit ↔ Parcel Matcher — Architecture

Principal-architect design for refactoring the current source-specific scripts
into a reusable entity-resolution platform: **any permit source × any parcel
source**, one cascade, one normalization layer, matchers that return data,
reporting at the edge.

---

## 1. Architecture review (where you are)

**Strengths (keep):**
- Real domain assets: `utils/legal.py` (lot/block/section/abstract/condo with
  discriminators), `utils/apn.py`, and `utils/address.py` (Saint/Mc/highway/
  FM=RM/MoPac + safe owner scorer) — now the **single source of truth**, tested.
- Sound cascade idea (confidence-ordered) already prototyped in `final_linkage.py`.
- Empirical method + `match_reason` / confidence columns.

**Problems this redesign fixes:**
| Problem | Today | Target |
|---|---|---|
| Source coupling | `run_tabs_match`, `run_austin`, … each re-read & re-map | one adapter per source → `PermitRecord` |
| Matching ⟷ I/O tangled | every matcher writes Excel | matchers return `MatchResult`; reporting is separate |
| Normalization drift | (mostly fixed) — was duplicated | enforced: matchers import normalizers only |
| No internal schema | columns differ per script | `PermitRecord` / `ParcelRecord` |
| No regression gate | manual `run_precision_check` | `validation/precision_gate` in CI |

**Verdict:** the target the prompt describes is the right one. My refinements:
(a) split normalization into **regional profiles** (Texas rules shouldn't be
global), (b) make **cascade order + confidence configurable** (address is often
higher-precision than legal — don't hard-code), (c) treat **geometry** as a
first-class spatial index (STRtree), not lat/lon only.

---

## 2. Folder structure

```
matcher/
├── final_linkage.py          # LinkageEngine + CLI entry point
├── config.py                 # cascade order, confidence map, thresholds, region profile
│
├── models/
│   ├── permit.py             # PermitRecord
│   ├── parcel.py             # ParcelRecord
│   └── match_result.py       # MatchResult, LinkageResult
│
├── source_adapters/
│   ├── base_source.py        # BasePermitSource, BaseParcelSource (ABCs)
│   ├── austin.py  tabs.py  attom.py  tcad_parcels.py
│   └── generic.py            # CSV + column-map driven (no code for simple sources)
│
├── normalizers/              # PURE functions, region-aware (= today's utils/*)
│   ├── address.py            # (move of utils/address.py)
│   ├── owner.py              # clean_owner, safe_owner_score
│   ├── apn.py  legal.py
│   └── profiles.py           # TEXAS profile: highway/FM/RM/IH/MoPac rules
│
├── matchers/
│   ├── base_matcher.py       # Matcher ABC: build_index(parcels) / match(permit)
│   ├── apn_matcher.py  legal_matcher.py  address_matcher.py
│   ├── geo_matcher.py  owner_matcher.py
│
├── validation/
│   ├── gold_dataset.py       # curated permit_id -> parcel_id truth set
│   └── precision_gate.py     # precision/recall vs gold; fails build on regression
│
└── reporting/
    ├── excel_report.py  diagnostics.py  coverage_report.py
```

> Keep `parcel_linkage.py` (the address library) as an external dependency the
> normalizers wrap.

---

## 3. Data models

```python
# models/permit.py
from dataclasses import dataclass, field
from typing import Optional

@dataclass(slots=True)
class PermitRecord:
    permit_id: str
    address: str = ""
    apn: str = ""
    owner: str = ""
    legal_description: str = ""
    zip: str = ""
    city: str = ""
    county: str = ""
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    source_name: str = ""
    raw_record: dict = field(default_factory=dict)   # provenance, never matched on
```
```python
# models/parcel.py — same shape, parcel side
@dataclass(slots=True)
class ParcelRecord:
    parcel_id: str
    apn: str = ""
    situs_address: str = ""
    owner: str = ""
    legal_description: str = ""
    zip: str = ""
    city: str = ""
    geometry: object = None        # shapely geom OR (lat, lon)
    source_name: str = ""
    raw_record: dict = field(default_factory=dict)
```
```python
# models/match_result.py
@dataclass(slots=True)
class MatchResult:
    permit_id: str
    parcel_id: str
    match_method: str        # APN_EXACT, LEGAL_SUBDIVISION_BLOCK_LOT, ADDRESS_HIGHWAY_NORMALIZED, ...
    confidence: int          # from config, by method
    score: float             # raw matcher score 0-100
    match_reason: str        # human-readable

@dataclass
class LinkageResult:
    matched: list[MatchResult]
    unmatched: list[PermitRecord]
```

---

## 4. Class design (the two interfaces that matter)

```python
# source_adapters/base_source.py
from abc import ABC, abstractmethod
from typing import Iterator

class BasePermitSource(ABC):
    name: str
    @abstractmethod
    def load(self) -> Iterator[PermitRecord]: ...

class BaseParcelSource(ABC):
    name: str
    @abstractmethod
    def load(self) -> Iterator[ParcelRecord]: ...
```
```python
# matchers/base_matcher.py
from abc import ABC, abstractmethod
from typing import Optional

class Matcher(ABC):
    method: str          # default method label
    def build_index(self, parcels: list[ParcelRecord]) -> None: ...  # blocking, built ONCE
    @abstractmethod
    def match(self, permit: PermitRecord) -> Optional[MatchResult]: ...
```

**Key rule:** a matcher knows *nothing* about the source. It receives
`PermitRecord` / `ParcelRecord`, calls normalizers, returns `MatchResult | None`.

---

## 5. Matching flow

```
permit_source.load() ──► [PermitRecord, ...]              parcel_source.load() ──► [ParcelRecord, ...]
                                   │                                    │
                                   │                     build_index() on each matcher (once)
                                   ▼                                    ▼
                         ┌─────────────────────────  LinkageEngine  ─────────────────────────┐
   ALL permits ─────────► APN ─unmatched─► LEGAL ─unmatched─► ADDRESS ─unmatched─► SPATIAL ─unmatched─► OWNER ─► UNMATCHED
                          │match           │match             │match               │match              │match
                          ▼                ▼                  ▼                    ▼                   ▼
                                       MatchResult[]  (each carries method/confidence/score/reason)
                                                           │
                                          reporting/  +  validation/precision_gate
```
Each stage processes **only** the permits the previous stage left unmatched
(set difference on `permit_id`).

---

## 6. Sequence diagram

```
CLI            Engine          PermitSrc   ParcelSrc   Matcher(i)        Reporter   PrecisionGate
 │ run(p,q)──────►│                                                                     
 │               │ load()──────────►│                                                   
 │               │◄──permits────────┤                                                   
 │               │ load()──────────────────────►│                                       
 │               │◄──parcels─────────────────────┤                                      
 │               │ build_index(parcels)──────────────────────►│ (once per matcher)      
 │               │ for matcher in cascade:                                              
 │               │   for permit in pending:                                            
 │               │     match(permit)─────────────────────────►│                        
 │               │◄──MatchResult|None────────────────────────┤                        
 │               │   pending = pending − matched                                       
 │               │ write(results)──────────────────────────────────────►│             
 │               │ check(results, gold)───────────────────────────────────────────►│  
 │◄──LinkageResult┤◄──pass/fail────────────────────────────────────────────────────┤  
```

---

## 7. Module responsibilities

| Module | Owns | Must NOT |
|---|---|---|
| `source_adapters/` | map raw rows → `PermitRecord`/`ParcelRecord`; source quirks (TABS JSON owner, ATTOM cols) | score, normalize, write output |
| `normalizers/` | pure string→string canonicalization, region profiles | read files, hold state |
| `matchers/` | blocking index + scoring + return `MatchResult` | know the source, write Excel |
| `models/` | data shapes | logic |
| `final_linkage.py` | cascade orchestration, set-difference, config wiring | parse files, format output |
| `reporting/` | Excel / diagnostics / coverage from `MatchResult[]` | match |
| `validation/` | precision/recall vs gold; regression gate | match |
| `config.py` | cascade order, confidence map, thresholds, active region profile | — |

---

## 8. Refactoring plan (incremental, never a big-bang)

> Each phase ships independently and keeps the system runnable.

- **Phase 0 — Safety net.** Add `tests/test_legal.py`, `test_apn.py`,
  `test_owner.py` (you have `test_address.py`). Pin a small `gold_dataset`.
- **Phase 1 — Models.** Add `models/`. No behavior change.
- **Phase 2 — Normalizers.** Move `utils/address.py`→`normalizers/address.py`,
  split owner into `normalizers/owner.py`, `utils/legal.py`→`normalizers/legal.py`,
  extract Texas rules into `normalizers/profiles.py`. (Re-export from old paths
  during transition so nothing breaks.)
- **Phase 3 — Adapters.** Wrap existing readers: `iter_permits`→`source_adapters/
  austin.py`/`tabs.py`; parcel reader→`tcad_parcels.py`. Output `PermitRecord`.
- **Phase 4 — Matchers.** Wrap each `run_*_match` core into a `Matcher` subclass
  returning `MatchResult` (delete the Excel calls inside). Keep algorithms intact.
- **Phase 5 — Engine.** `final_linkage.py` becomes the cascade over matchers.
- **Phase 6 — Reporting.** Move `write_signal_report`/`result_writer`→`reporting/`.
- **Phase 7 — Retire scripts.** Old `run_*` become 3-line CLI wrappers (or delete).

**File mapping:**
```
utils/address.py        → normalizers/address.py (+ owner.py)
utils/legal.py          → normalizers/legal.py
utils/apn.py            → normalizers/apn.py
run_apn_match.py        → matchers/apn_matcher.py
run_legal_match.py      → matchers/legal_matcher.py
run_address_match.py    → matchers/address_matcher.py + owner_matcher.py + adapters
run_geo_match.py        → matchers/geo_matcher.py
run_tabs_match.py       → source_adapters/tabs.py (+ uses engine)
run_austin.py           → source_adapters/austin.py
run_precision_check.py  → validation/precision_gate.py
write_signal_report     → reporting/excel_report.py
final_linkage.py        → matcher/final_linkage.py (engine)
```

---

## 9. Example code skeletons

```python
# config.py
from dataclasses import dataclass, field

@dataclass
class Config:
    region: str = "TEXAS"
    cascade: tuple = ("APN", "LEGAL", "ADDRESS", "SPATIAL", "OWNER")
    confidence: dict = field(default_factory=lambda: {
        "APN": 100, "LEGAL": 95, "SPATIAL": 95, "ADDRESS": 90, "OWNER": 80})
    thresholds: dict = field(default_factory=lambda: {
        "address_name": 88, "address_num_only": 95, "legal": 85, "owner": 90,
        "geo_meters": 50})
```
```python
# source_adapters/tabs.py
import json
from .base_source import BasePermitSource
from models.permit import PermitRecord

class TabsSource(BasePermitSource):
    name = "tabs"
    def __init__(self, path, county=None, city=None):
        self.path, self.county, self.city = path, county, city
    def load(self):
        import pandas as pd
        df = pd.read_csv(self.path, dtype=str).fillna("")
        if self.county: df = df[df.county.str.upper() == self.county.upper()]
        for r in df.to_dict("records"):
            owner = ""
            try: owner = json.loads(r.get("extended_data") or "{}").get("owner_name", "")
            except Exception: pass
            yield PermitRecord(
                permit_id=r.get("permit_number",""), address=r.get("address",""),
                owner=owner, zip=r.get("zip",""), city=r.get("city",""),
                county=r.get("county",""), source_name=self.name, raw_record=r)
```
```python
# matchers/apn_matcher.py
from collections import defaultdict
from .base_matcher import Matcher
from models.match_result import MatchResult
from normalizers.apn import normalize_apn

class ApnMatcher(Matcher):
    method = "APN_EXACT"
    def __init__(self, confidence=100): self.confidence = confidence
    def build_index(self, parcels):
        self.by_apn = defaultdict(list)
        for p in parcels:
            k = normalize_apn(p.apn)
            if k: self.by_apn[k].append(p)
    def match(self, permit):
        k = normalize_apn(permit.apn)
        if not k: return None
        hits = self.by_apn.get(k)
        if not hits or len(hits) > 1:        # ambiguous -> let a later stage try
            return None
        return MatchResult(permit.permit_id, hits[0].parcel_id, self.method,
                           self.confidence, 100.0, f"APN exact {k}")
```
```python
# matchers/address_matcher.py  (cascade inside, returns MatchResult)
from normalizers.address import norm_address
# ... build_index -> by_block/(zip,num), by_num_name, by_num (as today) ...
# match() runs ZIP+NUM -> NUM+NAME -> NUM_ONLY, picks method label
#   ADDRESS_EXACT / ADDRESS_HIGHWAY_NORMALIZED / ADDRESS_NUM_ONLY, returns MatchResult|None
```
```python
# final_linkage.py
class LinkageEngine:
    def __init__(self, matchers, config): self.matchers, self.cfg = matchers, config
    def run(self, permit_source, parcel_source):
        parcels = list(parcel_source.load())
        for m in self.matchers: m.build_index(parcels)
        pending = list(permit_source.load())
        matched = []
        for m in self.matchers:                      # already in cascade order
            still = []
            for permit in pending:
                res = m.match(permit)
                (matched.append(res) if res else still.append(permit))
            pending = still
        return LinkageResult(matched=matched, unmatched=pending)

def final_linkage(permit_source, parcel_source, config=Config()):
    engine = LinkageEngine(build_cascade(config), config)
    return engine.run(permit_source, parcel_source)
```
```python
# validation/precision_gate.py
def evaluate(results, gold: dict[str, str]):
    pred = {r.permit_id: r.parcel_id for r in results}
    keys = pred.keys() & gold.keys()
    correct = sum(pred[k] == gold[k] for k in keys)
    precision = correct / max(len(keys), 1)
    recall = correct / max(len(gold), 1)
    return {"precision": precision, "recall": recall, "n": len(keys)}

def gate(results, gold, min_precision=0.95):
    m = evaluate(results, gold)
    assert m["precision"] >= min_precision, f"precision regressed: {m}"
    return m
```
```python
# tests/test_legal.py
from normalizers.legal import parse_legal, match_legal
def _s(a,b): return match_legal(parse_legal(a), parse_legal(b))["score"]
def test_exact():        assert _s("LOT 8 BRIARPATCH","LOT 8 BRIARPATCH") == 100
def test_section_guard():assert _s("MILWOOD SEC 27A BLK E LOT 17",
                                   "MILWOOD SEC 12 BLK E LOT 17") < 85
```

---

## 10. Future extension — new states & counties

**A new source = one adapter.** A new *region* = one normalizer profile.

1. **New permit source** (e.g. Harris County): add `source_adapters/harris.py`
   mapping its columns → `PermitRecord`. Zero matcher changes. Trivial CSVs can
   use `generic.py` with a column-map dict — *no code*.
2. **New region normalization**: `normalizers/profiles.py` holds per-region rule
   sets (TX highway/FM/RM today). California/Florida get their own profile;
   `config.region` selects it. Matchers stay region-agnostic.
3. **New parcel provider** (ATTOM vs county GIS): add a `BaseParcelSource`;
   `geometry` carries shapely polygons → `geo_matcher` uses an STRtree
   (`SPATIAL_CONTAINS`) instead of point distance, automatically.
4. **Tuning per deployment**: `Config` (cascade order, confidence, thresholds) is
   data, not code — a county can reorder ADDRESS↔LEGAL or relax a threshold
   without touching matchers.
5. **Build-vs-buy seam**: because matchers are behind one interface, the fuzzy
   `AddressMatcher`/`OwnerMatcher` could later be swapped for a **Splink**-backed
   probabilistic matcher (learned weights, calibrated probability) while APN and
   Legal stay custom. The cascade and reporting don't change.

**Registry pattern** ties it together:
```python
SOURCES  = {"tabs": TabsSource, "austin": AustinSource, "attom": AttomSource}
MATCHERS = {"APN": ApnMatcher, "LEGAL": LegalMatcher, "ADDRESS": AddressMatcher,
            "SPATIAL": GeoMatcher, "OWNER": OwnerMatcher}
# new source/matcher = add one line.
```

---

## Performance notes (2.5M permits × 500k parcels)
- **Build each matcher's blocking index once** over the parcel list; never
  iterate parcels per permit.
- Blocking keys: APN (dict), legal (subdivision+lot), address ((zip,num)/(num,
  name)/num), spatial (STRtree), owner (first-name token).
- The cascade **shrinks the working set** each stage, so the expensive fuzzy
  stages (address/owner) see only the residue APN/legal couldn't match.
- Stream sources with generators; keep only `PermitRecord` fields, not raw frames,
  in hot loops. Current Python per-record loop handles this in minutes — adequate;
  parallelize by permit chunk only if needed.

---

## Bottom line
The prompt's target is correct; you're ~30% there (normalizers consolidated +
tested, cascade prototyped). Do it in the **7 incremental phases** above — the
highest-leverage first moves are **models + the `Matcher` interface returning
`MatchResult`** (kills the Excel-in-matcher coupling) and the **precision gate**.
Keep your Texas domain logic exactly as-is; it's the moat — just move it behind
`normalizers/profiles.py` so the rest of the platform stays region-agnostic.
```
