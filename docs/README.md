# Method Documentation

One document per matching method ("signal"). Each links a permit to an assessor
parcel using a single kind of detail, fully offline and deterministic.

| # | Method | Detail used | Coverage | Precision vs APN | Doc |
|---|---|---|---|---|---|
| 1 | APN | parcel number | 85.1% | ~100% (exact) | [01_apn_match.md](01_apn_match.md) |
| 2 | Address | street address | 81.0% | 96.31% | [02_address_match.md](02_address_match.md) |
| 3 | Geo | GPS coordinates | 72.3% | 96.55% | [03_geo_match.md](03_geo_match.md) |
| 4 | Legal | legal description | 64.9% | 93.84% | [04_legal_match.md](04_legal_match.md) |

- **Union of all four:** 93.3% of permits match by at least one method.
- **Why not 100%?** → [05_coverage_gap_analysis.md](05_coverage_gap_analysis.md)
  (reasons, metrics, and the improvement roadmap).
- **Per-method match/no-match counts + reasons** →
  [06_match_diagnostics.md](06_match_diagnostics.md)
  (every reason quantified for APN / Address / Geo / Legal).
- **Engineering roadmap (ranked by ROI)** →
  [07_engineering_roadmap.md](07_engineering_roadmap.md)
  (failure taxonomy, per-method improvements, fusion layer, validation plan).
- **Geo matching redesign** →
  [08_geo_redesign.md](08_geo_redesign.md)
  (geocoding, point-in-polygon, dynamic radius, spatial indexing).
- **Address normalization analysis** →
  [09_address_normalization.md](09_address_normalization.md)
  (271k mismatches categorized, the Saint→Street bug, synonym dict, code).
- **Unmatching patterns catalog** →
  [10_unmatching_patterns.md](10_unmatching_patterns.md)
  (every failure reason across all 4 methods, with counts + the 4 root families).
- Combined / incremental / precision analysis: see [../COVERAGE_REPORT.md](../COVERAGE_REPORT.md).
- Dataset: 2,361,771 Austin permits → 447,568 Travis County (ATTOM) parcels.

Each doc follows the same template: **Purpose · Inputs · Algorithm · Parameters ·
Results · Failure modes · Improvements · Run.**
