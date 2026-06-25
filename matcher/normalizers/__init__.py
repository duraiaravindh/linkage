"""
Normalizers — the single source of truth for all string canonicalization.

These re-export the canonical implementations (currently in utils/*, tested in
tests/). Matchers import from here so they never touch raw normalization or a
specific source's quirks.
"""
