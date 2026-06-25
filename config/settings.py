"""
Global configuration for the Parcel Linkage Agent (offline / rule-based).
"""

# Confidence tiers and the action each tier triggers.
#
#   cumulative confidence  ->  tier  ->  action
#
# Tiers are evaluated high-to-low; the first threshold met wins.
CONFIDENCE_THRESHOLDS = {
    # If cumulative confidence reaches this, stop escalating (Signal F still
    # runs as a final sanity check — see orchestrator).
    "auto_accept": 90,

    # Lower bound (inclusive) of cumulative confidence for each tier.
    "tiers": {
        "A": 85,   # auto-accept
        "B": 65,   # accept with light review
        "C": 40,   # manual review required
        "D": 0,    # unresolved / reject
    },

    "tier_actions": {
        "A": "auto_accept",
        "B": "accept_with_review",
        "C": "route_to_manual_review",
        "D": "unresolved_no_reliable_match",
    },
}

# Signal B (geo) match radius, in meters.
GEO_MATCH_RADIUS_M = 75.0

# Signal D (entity) minimum fuzzy-name ratio to count as a match (0-1).
ENTITY_NAME_MIN_RATIO = 0.80

# Signal F (value) acceptable loan-to-assessed-value band before flagging.
VALUE_SANITY_MIN_RATIO = 0.20   # loan far below assessed value -> flag
VALUE_SANITY_MAX_RATIO = 5.00   # loan far above assessed value -> flag
