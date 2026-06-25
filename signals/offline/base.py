"""
Offline Base Signal — rule-based, no API calls.

Mirrors the LLM BaseSignal interface (same run / has_required_input signature,
same result shape) so the orchestrator can swap modes without changes. The
`client` arg is accepted for parity and ignored.
"""

from __future__ import annotations


class BaseSignal:
    signal_id = "?"
    name = "base"

    def __init__(self, client=None):
        self.client = client  # unused offline; kept for interface parity

    def has_required_input(self, loan: dict, prior_results: dict) -> bool:
        raise NotImplementedError

    def run(self, loan: dict, prior_results: dict, conversation_history: list) -> dict:
        raise NotImplementedError

    def _result(self, status: str, confidence: int = 0,
                matched_parcels=None, flags=None, **extra) -> dict:
        result = {
            "signal_id": f"Signal_{self.signal_id}",
            "status": status,
            "confidence": int(confidence),
            "matched_parcels": matched_parcels or [],
            "flags": flags or [],
        }
        result.update(extra)
        return result
