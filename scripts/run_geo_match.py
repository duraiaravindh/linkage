"""
Standalone evaluation of the GEO signal ONLY.

Matches permits to parcels purely on coordinate proximity (APN, address, legal
ignored). Parcels are projected to local meters and bucketed into a grid; each
permit searches its cell + 8 neighbours for the nearest parcel within a radius.
Writes output/geo_matches.xlsx.

Run from project root:
  python -m scripts.run_geo_match
"""

import os
import sys
import time
import math
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from utils.signal_eval import (read_parcels, iter_permits, write_signal_report,
                               Collector, OUTPUT, s)

# matched if the nearest parcel is within this many metres.
GEO_THRESHOLD_M = 50.0

PARCEL_COLS = ["ParcelNumberAlternate", "PropertyLatitude", "PropertyLongitude"]
PERMIT_COLS = ["Permit Num", "Latitude", "Longitude"]

M_PER_DEG_LAT = 110_540.0


def _to_float(v):
    try:
        return float(s(v))
    except ValueError:
        return None


def main():
    t0 = time.time()

    print("Projecting + grid-indexing parcels ...")
    parcels = read_parcels(PARCEL_COLS)
    lats, lons, apns = [], [], []
    for rec in parcels.to_dict("records"):
        la, lo = _to_float(rec.get("PropertyLatitude")), _to_float(rec.get("PropertyLongitude"))
        if la is None or lo is None:
            continue
        lats.append(la); lons.append(lo); apns.append(s(rec.get("ParcelNumberAlternate")))

    lats = np.array(lats); lons = np.array(lons)
    lat0 = float(np.median(lats))
    m_per_deg_lon = 111_320.0 * math.cos(math.radians(lat0))
    # project to local metres
    px = lons * m_per_deg_lon
    py = lats * M_PER_DEG_LAT
    apns = np.array(apns, dtype=object)

    cell = GEO_THRESHOLD_M
    grid = defaultdict(list)
    cx = np.floor(px / cell).astype(int)
    cy = np.floor(py / cell).astype(int)
    for i in range(len(px)):
        grid[(cx[i], cy[i])].append(i)
    print(f"  {len(px):,} geocoded parcels in {len(grid):,} cells "
          f"({time.time()-t0:.0f}s)")

    col = Collector()
    n = 0
    for rec in iter_permits(PERMIT_COLS):
        n += 1
        pid = s(rec.get("Permit Num"))
        la, lo = _to_float(rec.get("Latitude")), _to_float(rec.get("Longitude"))
        if la is None or lo is None:
            col.add_unmatch({"permit_id": pid, "permit_lat": "", "permit_lon": "",
                             "parcel_apn": "", "distance_m": "", "geo_score": 0,
                             "matched": False})
            if n % 400_000 == 0:
                print(f"  {n:,} permits ({time.time()-t0:.0f}s)")
            continue

        qx, qy = lo * m_per_deg_lon, la * M_PER_DEG_LAT
        gx, gy = int(qx // cell), int(qy // cell)
        best_d, best_apn = float("inf"), ""
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((gx + dx, gy + dy), ()):
                    d = math.hypot(qx - px[i], qy - py[i])
                    if d < best_d:
                        best_d, best_apn = d, apns[i]

        matched = best_d <= GEO_THRESHOLD_M
        score = round(max(0.0, 100 * (1 - best_d / GEO_THRESHOLD_M))) if matched else 0
        row = {"permit_id": pid, "permit_lat": la, "permit_lon": lo,
               "parcel_apn": best_apn if best_d != float("inf") else "",
               "distance_m": round(best_d, 1) if best_d != float("inf") else "",
               "geo_score": score, "matched": matched}
        if matched:
            col.add_match(row, score=score)
        else:
            col.add_unmatch(row)
        if n % 400_000 == 0:
            print(f"  {n:,} permits ({time.time()-t0:.0f}s)")

    summary = col.summary(time.time() - t0)
    print("\nGeo signal:", summary)
    write_signal_report("Geo", os.path.join(OUTPUT, "geo_matches.xlsx"),
                        col.matched, col.unmatched, summary)


if __name__ == "__main__":
    main()
