# Method 3 — Geo Match (coordinates)

**Best *unique* rescuer.** After APN + Address + Legal, geo still adds 29,052
permits no other signal caught — valid coordinates where the keys and address fail.

- Code: [`scripts/run_geo_match.py`](../scripts/run_geo_match.py)
- Coverage: **72.28%** (1,707,057 permits)
- Precision: **96.55%** vs APN ground truth

---

## Purpose
Match on physical proximity: the parcel whose point is closest to the permit's
coordinates (within a radius).

## Inputs
| Side | Columns |
|---|---|
| Parcel | `PropertyLatitude`, `PropertyLongitude` |
| Permit | `Latitude`, `Longitude` |

## Algorithm
1. **Project** lat/lon to local metres (equirectangular about the median parcel
   latitude): `x = lon·111320·cos(lat₀)`, `y = lat·110540`.
2. **Grid-bucket** every parcel into 50 m cells: `cell = (⌊x/50⌋, ⌊y/50⌋)`.
3. For a permit, project it, find its cell, and scan that **cell + 8 neighbours**
   for the nearest parcel (Euclidean metres).
4. **Matched** if the nearest parcel is ≤ **50 m**. Score = `100·(1 − d/50)`.

Pure `numpy` — no scipy/sklearn. The grid bounds candidates to a handful, so a
full pass over 2.36M permits stays fast.

```python
gx, gy = int(qx//50), int(qy//50)
best = min(hypot(qx-px[i], qy-py[i])
           for dx in (-1,0,1) for dy in (-1,0,1)
           for i in grid.get((gx+dx, gy+dy), ()))
matched = best <= 50
```

## Parameters
- `GEO_THRESHOLD_M = 50.0` — match radius and grid-cell size. The 3×3 cell search
  guarantees any parcel within 50 m is found.

## Results
- **Coverage 72.28%**, **precision 96.55%** (1,530,753 / 1,585,392 agree with APN).
- Unique contribution beyond APN+Address+Legal: **+29,052** permits.

## Failure modes
- ~15% of permits have **blank coordinates** → no match possible.
- **Rooftop vs parcel-centroid** offset can exceed 50 m on large lots, or fall on
  a neighbour for small urban lots.
- Dense multi-unit sites: the nearest centroid may not be the correct unit parcel.

## Improvements
- **Point-in-polygon** against true parcel geometry (shapefile) instead of
  centroid distance — removes the radius guesswork entirely.
- **Property-type-aware radius** (tight urban infill, wide rural).
- Return *all* parcels within radius + distance-based confidence, so ambiguous
  multi-parcel hits are flagged rather than silently resolved to the nearest.

## Run
```bash
python -m scripts.run_geo_match      # -> output/geo_matches.xlsx
```
