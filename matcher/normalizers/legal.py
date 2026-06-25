"""Legal-description parsing + scoring (canonical impl: utils.legal)."""
from utils.legal import (
    parse_legal, match_legal, components_from_parts, parcel_components,
    subdiv_key,
)

__all__ = ["parse_legal", "match_legal", "components_from_parts",
           "parcel_components", "subdiv_key"]
