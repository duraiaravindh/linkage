# Geo Matching — Redesign

**Goal:** increase geo coverage while keeping precision > 95%.

**Measured today:** geo coverage **72.28%**, precision vs APN **96.55%**.
Failures: blank coordinates **311,642 (13.2%)**, no parcel nearby **204,115
(8.64%)**, nearest > 50 m **138,957 (5.88%)**.

---

## 0. Honest framing — signal coverage vs union coverage

Before any redesign, separate two numbers, or you will over-claim:

- **Geo *signal* coverage** (72%) — how often geo alone fires. The redesign can
  push this to ~83–85%.
- **Union coverage** (93.3%) — geo's *marginal* contribution. Most permits geo
  would newly match are **already** matched by APN/address, so the redesign adds
  only **~1.5–2.5% to union**.

So the redesign's primary value is **precision + independence** (a clean,
independent geo vote strengthens the fusion/corroboration rule that delivers the
≥95% goal), with a smaller union gain. Frame ROI accordingly.

---

## 1. Failure analysis

| Failure | Count | % | Root cause | Category | Geo-fixable? |
|---|---|---|---|---|---|
| Blank coordinates | 311,642 | 13.2% | source has no lat/lon | Data Quality | **Yes — geocode** |
| No parcel nearby | 204,115 | 8.64% | parcel not in file at that location | **Data Gap** | No (needs complete parcel file) |
| Nearest > 50 m | 138,957 | 5.88% | centroid offset / sparse rural / radius too tight | Matcher Limitation | **Yes — PIP + dynamic radius** |

**Key point:** 8.64% is a data gap, not a geo bug. Geo redesign targets the 13.2%
(geocoding) and 5.88% (PIP/radius) — ~19% of permits, of which the *recoverable,
non-redundant* slice is far smaller.

---

## 2. Geocoding strategy (for the 13.2% blank coordinates)

### 2.1 The independence trap (precision-critical)
The cheapest geocoder is to look the permit address up in your **parcel address
index** and borrow that parcel's centroid. **Do not use this as the geo signal** —
it just re-derives the address match, so geo would no longer be an *independent*
corroborator, and your fusion precision guard collapses. Use an **external**
geocoder so geo stays independent of address.

### 2.2 Recommended offline geocoder: TIGER/Line centerline interpolation
Use Census **TIGER/Line address-range edges** (free, offline) to interpolate a
point from the street + number, independent of your parcel file.

```python
# Offline geocoder over TIGER/Line edges (addrfeat shapefiles per county).
# Each edge has LFROMADD/LTOADD/RFROMADD/RTOADD ranges + a LineString geometry.
import geopandas as gpd
from shapely.geometry import Point

edges = gpd.read_file("tl_2024_48453_addrfeat.shp")  # Travis County

def geocode(number, street_name_key, zip5):
    cand = edges[(edges["FULLNAME_KEY"] == street_name_key) &
                 (edges["ZIPL"].astype(str).str[:5] == zip5)]
    for _, e in cand.iterrows():
        lo, hi = _range(e)                 # parse L/R from/to add
        if lo <= number <= hi and lo != hi:
            frac = (number - lo) / (hi - lo)
            return e.geometry.interpolate(frac, normalized=True)  # Point
    return None
```

### 2.3 Pipeline
1. For blank-coord permits, normalize the address (reuse `parcel_linkage`).
2. Geocode → point. Tag the result `geo_source = "geocoded"` (lower confidence
   than `geo_source = "permit_gps"`).
3. Run the same parcel match (PIP/nearest) on the geocoded point.

**Precision guard:** require geocoded-point matches to be confirmed by a second
signal (address/legal) before auto-accept; or only use them to break ties.
Geocoding precision ≈ 85–95% (interpolation error), so geocoded geo alone is
**not** ≥95% — only corroborated.

**Coverage:** geo *signal* +~10%; **union +~1–2%** (only blank-coord permits that
are also APN- and address-missed).

---

## 3. Point-in-polygon matching (for the 5.88% > 50 m, and precision)

### 3.1 Dependency: you need parcel **geometry** (polygons)
The current ATTOM CSV has only centroids (`PropertyLatitude/Longitude`).
Point-in-polygon requires a **parcel polygon layer** — Travis CAD publishes one
(see `spatial_layer_source_matrix.xlsx`). Acquire it as a shapefile/GeoJSON.

### 3.2 Why PIP beats radius
Containment is exact: a permit point either falls inside a parcel polygon or not.
This removes the radius guesswork entirely and is inherently ~100% precise
(except stacked condos — see §4).

```python
from shapely import STRtree, Point
from shapely.geometry import shape

polys = [shape(f["geometry"]) for f in parcels_geojson]   # parcel polygons
apns  = [f["properties"]["apn"] for f in parcels_geojson]
tree  = STRtree(polys)                                     # spatial index (R-tree)

def match_pip(lat, lon):
    pt = Point(lon, lat)
    for i in tree.query(pt, predicate="contains"):         # shapely 2.x
        return apns[i]                                      # exact containment
    return None                                            # fall back to nearest
```

### 3.3 PIP + nearest fallback
1. PIP first → if a polygon contains the point, accept (exact).
2. Else nearest-polygon **boundary** distance within a dynamic radius (§5).

**Coverage:** recovers part of the 5.88% (points just outside a centroid radius but
inside/near the real polygon). **Precision:** ++ (containment).

---

## 4. Parcel centroid alternatives

Today both sides are points, and the permit point (often a **rooftop**) vs the
parcel **centroid** can be tens of metres apart on large/irregular lots — the main
cause of the 5.88%.

| Option | Pro | Con |
|---|---|---|
| Centroid (now) | simple | offset on large/L-shaped lots |
| **Polygon + PIP** | exact, no radius | needs geometry |
| `polygon.representative_point()` | always inside the lot | still a point |
| Building-footprint layer | matches rooftop permits | extra data |

**Recommendation:** move to polygons (PIP); if geometry is unavailable, use the
**lot size** (`AreaLotAcres`/`AreaLotSF`, present in ATTOM) to set a per-parcel
radius ≈ `sqrt(lot_area/π)` so big lots get a proportionally larger tolerance.

```python
import math
def parcel_radius_m(lot_sf, floor=20, cap=200):
    if not lot_sf:
        return 50
    r = math.sqrt(float(lot_sf) * 0.092903 / math.pi)   # sf->m2, circle radius
    return max(floor, min(cap, r))
```

---

## 5. Dynamic radius logic (when no polygons)

A single 50 m radius over-reaches in dense urban infill and under-reaches rural.
Pick radius from **local parcel density** (data-driven, no land-use table needed):

```python
# Precompute density: parcels per 200 m cell. Sparse -> larger radius.
def dynamic_radius(density):           # density = parcels within 200 m
    if density >= 40:   return 25      # dense urban -> tight (avoid neighbors)
    if density >= 10:   return 50      # suburban
    if density >= 3:    return 100     # exurban
    return 200                         # rural
```

Combine with §4 lot-size radius: `radius = min(density_radius, max(50, lot_radius))`.
Tight radius in dense areas is also a **precision** measure (prevents matching the
neighbour).

---

## 6. Rural vs urban handling

| | Urban / infill | Rural |
|---|---|---|
| Radius | 25 m (tight) | 150–200 m |
| Risk | wrong neighbour, stacked condos | sparse parcels, big lots |
| Strategy | **PIP mandatory**; require unit/legal to disambiguate stacked units | wide radius OK; lot-size radius; precision still high (few parcels) |

**Stacked condos** are the one geo precision hole: many units share one footprint,
so PIP returns the building, not the unit. Resolve the unit via **legal/APN**, not
geo. In the fusion layer, mark geo on high-density/condo parcels as
"building-level only."

---

## 7. Spatial indexing strategy

| Stage | Index | Notes |
|---|---|---|
| Now (points, 50 m) | uniform **grid hash** (numpy) | O(1), already fast |
| Points + dynamic radius | grid hash (variable query window) | query ⌈r/cell⌉ rings |
| **Polygons (PIP)** | **shapely `STRtree`** (R-tree) | `query(pt, predicate="contains")` |
| Nearest polygon boundary | `STRtree.nearest()` | shapely 2.x |

Dependencies to add: `shapely>=2.0`, `geopandas` (for loading the polygon +
TIGER layers). Build the STRtree once at startup.

---

## 8. Coverage & precision estimates

| Change | Geo signal | Union | Precision | Effort |
|---|---|---|---|---|
| Geocode blank coords (TIGER, external) | +~10% | **+1–2%** | 85–95% alone → use corroborated | Med (data + code) |
| Point-in-polygon | +~2–3% | +~0.3% | **++ (~100% containment)** | Med (needs geometry) |
| Dynamic / lot-size radius | +~1–2% | +~0.2% | + (tight urban) | Low |
| **No-parcel-nearby (8.64%)** | — | — | — | **Not geo-fixable** (data gap) |

**Net:** geo *signal* 72% → ~83–85%; **union +~1.5–2.5%**; precision held > 95%
via PIP-first + geocoded-only-if-corroborated + condo guard.

> The 8.64% "no parcel nearby" is the parcel-absent data gap and bounds geo from
> above — no geocoding or PIP recovers a parcel that isn't in the file.

---

## 9. Unified geo resolver (Python)

```python
import math
from shapely import STRtree, Point

class GeoResolver:
    def __init__(self, parcels):
        # parcels: list of dicts {apn, lat, lon, lot_sf, density, poly?(optional)}
        self.apns = [p["apn"] for p in parcels]
        self.has_poly = all(p.get("poly") for p in parcels)
        if self.has_poly:
            self.tree = STRtree([p["poly"] for p in parcels])
        else:
            self._build_grid(parcels)   # 50 m grid hash fallback (current method)
        self.lot_sf = [p.get("lot_sf") for p in parcels]
        self.density = [p.get("density", 10) for p in parcels]

    def match(self, lat, lon, source="permit_gps"):
        pt = Point(lon, lat)
        if self.has_poly:
            for i in self.tree.query(pt, predicate="contains"):
                return self._result(i, 0.0, source, "contains")
            i = int(self.tree.nearest(pt))                 # nearest polygon
            d = self._boundary_dist(i, pt)
            r = self._radius(i)
            return self._result(i, d, source, "near") if d <= r else None
        # point fallback (no polygons): dynamic-radius nearest centroid
        i, d = self._nearest_centroid(lat, lon)
        if i is None:
            return None
        r = self._radius(i)
        return self._result(i, d, source, "near") if d <= r else None

    def _radius(self, i):
        # density-based, widened by lot size; tighter in dense areas (precision)
        dens = self.density[i]
        base = 25 if dens >= 40 else 50 if dens >= 10 else 100 if dens >= 3 else 200
        lot = self.lot_sf[i]
        lotr = math.sqrt(float(lot) * 0.092903 / math.pi) if lot else 0
        return min(base, max(50, lotr)) if base > 50 else base

    def _result(self, i, dist, source, how):
        # geocoded matches are lower confidence -> must be corroborated to accept
        conf = 0.98 if how == "contains" else 0.95 if source == "permit_gps" else 0.85
        return {"apn": self.apns[i], "distance_m": round(dist, 1),
                "source": source, "how": how, "confidence": conf}
```

Wire-up:
1. Load parcels (+ polygons if available, + `AreaLotSF`, + precomputed density).
2. For permits with GPS → `match(lat, lon, "permit_gps")`.
3. For blank-coord permits → geocode (TIGER) → `match(lat, lon, "geocoded")`.
4. Feed the result into the **fusion layer** (07_engineering_roadmap §3): geocoded
   or `near` geo accepted only with a corroborating signal; `contains` can stand
   alone.

---

## 10. Validation & precision guards

- **PIP `contains`** → treat as ground-truth-grade (auto-accept).
- **`near` within radius** → accept alone only in low density; else require
  corroboration.
- **`geocoded`** → never auto-accept alone (interpolation error); corroborate.
- **Condo/high-density** → geo is building-level; disambiguate unit via legal/APN.
- **Regression metric:** geo precision vs APN (today 96.55%) must not drop after
  the change — re-run `scripts/run_precision_check.py`.
- **New diagnostic:** `scripts/analyze_geo_offsets.py` — distribution of
  permit-GPS → matched-parcel distance, split by parcel density, to tune the
  radius bands empirically before rollout.
```

---

## Summary

The geo redesign is **precision-first**: point-in-polygon (needs a parcel polygon
layer) makes geo nearly exact and removes the radius guesswork; TIGER-based
geocoding recovers blank-coordinate permits but must stay **external** (to remain
independent) and **corroborated** (to stay ≥95%). Real union gain is modest
(~1.5–2.5%) because geo overlaps APN/address; the 8.64% "no parcel nearby" is a
data-completeness ceiling geo cannot break. Biggest wins, in order: **(1) parcel
polygons + PIP** (precision + independence), **(2) TIGER geocoding** (signal +
small union), **(3) density/lot dynamic radius** (precision).
