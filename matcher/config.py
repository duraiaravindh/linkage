"""Configuration: cascade order, confidence map, thresholds, region profile.

All data, not code — a county/deployment can reorder the cascade or relax a
threshold without touching matchers.
"""
from dataclasses import dataclass, field


@dataclass
class Config:
    region: str = "TEXAS"
    # Cascade order = confidence order. Each stage only sees prior unmatched.
    cascade: tuple = ("APN", "LEGAL", "ADDRESS", "SPATIAL", "OWNER")
    confidence: dict = field(default_factory=lambda: {
        "APN": 100, "LEGAL": 95, "SPATIAL": 95, "ADDRESS": 90, "OWNER": 80,
    })
    thresholds: dict = field(default_factory=lambda: {
        "address_name": 88, "address_num_only": 95,
        "legal": 85, "owner": 90, "geo_meters": 50,
    })
