"""
Parcel Linkage Agent — Orchestrator
Runs all 6 signals in sequence, auto-escalates on low confidence,
chains outputs between signals, and produces a final linkage result.
"""

import json
import logging
from datetime import datetime
from typing import Optional

from utils.confidence import ConfidenceAggregator
from utils.result_writer import ResultWriter
from config.settings import CONFIDENCE_THRESHOLDS

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def _load_signal_classes():
    """Import the offline (rule-based) SignalP..F classes."""
    from signals.offline.signal_p_apn import SignalP
    from signals.offline.signal_a_address import SignalA
    from signals.offline.signal_b_geo import SignalB
    from signals.offline.signal_c_legal import SignalC
    from signals.offline.signal_d_entity import SignalD
    from signals.offline.signal_e_recording import SignalE
    from signals.offline.signal_f_value import SignalF
    return {"P": SignalP, "A": SignalA, "B": SignalB, "C": SignalC,
            "D": SignalD, "E": SignalE, "F": SignalF}


class ParcelLinkageAgent:
    """
    Orchestrates the rule-based parcel-matching signals for one input record.
    Auto-escalates through signals until confidence reaches the accept threshold.
    Offline / deterministic — no API key, no network.
    """

    def __init__(self):
        logger.info("Rule-based signals (offline, no API calls).")
        classes = _load_signal_classes()
        self.signals = {sid: cls(None) for sid, cls in classes.items()}
        self.aggregator = ConfidenceAggregator()
        self.writer = ResultWriter()

    def run(self, record: dict) -> dict:
        """
        Link a single input record (any subset of property details) to parcel(s).
        Returns a linkage result with the matched parcel(s) and a confidence score.
        """
        record_id = record.get("record_id", "UNKNOWN")
        logger.info(f"=== Linking record {record_id} to parcel ===")

        # Conversation history shared across all signals for this record
        conversation_history = []
        signal_results = {}
        matched_parcels = []
        cumulative_confidence = 0

        # Fresh aggregator per record so confidence does not bleed across records.
        self.aggregator = ConfidenceAggregator()

        # Priority order: P (exact APN) first, then matching signals, F last as
        # the value sanity check. Only signals available in this mode are run.
        priority = ["P", "A", "B", "D", "C", "E", "F"]
        signal_order = [s for s in priority if s in self.signals]
        auto_accepted = False

        for signal_id in signal_order:
            signal = self.signals[signal_id]

            # Once confidence has hit auto_accept, stop escalating: skip the
            # remaining matching signals but still run F (final sanity check).
            if auto_accepted and signal_id != "F":
                logger.info(f"Signal {signal_id}: skipped (auto-accept reached)")
                signal_results[signal_id] = {"status": "skipped", "reason": "auto_accept_reached"}
                continue

            # Skip signal if the record doesn't include the detail it needs
            if not signal.has_required_input(record, signal_results):
                logger.info(f"Signal {signal_id}: skipped (detail not provided)")
                signal_results[signal_id] = {"status": "skipped", "reason": "detail_not_provided"}
                continue

            logger.info(f"Signal {signal_id}: running...")

            # Run signal — passes conversation history for context
            result = signal.run(
                loan=record,
                prior_results=signal_results,
                conversation_history=conversation_history,
            )

            signal_results[signal_id] = result
            confidence = result.get("confidence", 0)
            logger.info(f"Signal {signal_id}: confidence={confidence}, status={result.get('status')}")

            # Accumulate matched parcels from this signal
            if result.get("matched_parcels"):
                matched_parcels = self._merge_parcels(matched_parcels, result["matched_parcels"])

            # Update cumulative confidence
            cumulative_confidence = self.aggregator.update(signal_id, result, signal_results)
            logger.info(f"Cumulative confidence after Signal {signal_id}: {cumulative_confidence}")

            # If confidence is already very high, stop escalating after this
            # signal (Signal F still runs as the final sanity check).
            if cumulative_confidence >= CONFIDENCE_THRESHOLDS["auto_accept"] and not auto_accepted:
                logger.info(f"Confidence {cumulative_confidence} >= {CONFIDENCE_THRESHOLDS['auto_accept']}. "
                            f"Stopping escalation; only Signal F will still run.")
                auto_accepted = True

        # Final result assembly
        final_result = self._assemble_result(record, signal_results, matched_parcels, cumulative_confidence)

        # Write result to output
        self.writer.write(final_result)

        logger.info(f"=== Record {record_id} linked: "
                    f"tier={final_result['tier']}, "
                    f"parcels={len(matched_parcels)}, "
                    f"confidence={cumulative_confidence} ===")

        return final_result

    def _merge_parcels(self, existing: list, new_parcels: list) -> list:
        """Merge parcel lists, deduplicating by APN."""
        existing_apns = {p["apn"] for p in existing if p.get("apn")}
        for parcel in new_parcels:
            if parcel.get("apn") and parcel["apn"] not in existing_apns:
                existing.append(parcel)
                existing_apns.add(parcel["apn"])
            elif not parcel.get("apn"):
                existing.append(parcel)
        return existing

    # Which detail field(s) in the input record each signal consumes.
    DETAIL_FIELDS = {
        "parcel_number (APN)": ["apn", "parcel_number"],
        "address": ["property_address"],
        "coordinates": ["latitude", "longitude"],
        "legal_description": ["legal_description"],
        "owner/entity": ["borrower_name", "grantor_name", "owner_name"],
        "recording_reference": ["instrument_number", "book", "page", "recording"],
        "value": ["subject_value", "assessed_value", "loan_amount"],
    }

    def _provided_details(self, record: dict) -> list:
        """List the kinds of identifying detail actually present in the record."""
        provided = []
        for label, fields in self.DETAIL_FIELDS.items():
            if any(record.get(f) for f in fields):
                provided.append(label)
        return provided

    def _assemble_result(self, record: dict, signal_results: dict,
                         matched_parcels: list, confidence: int) -> dict:
        """Assemble the final parcel-linkage result for one input record."""
        tier = self.aggregator.get_tier(confidence)
        flags = self._collect_flags(signal_results)
        linked = matched_parcels[0]["apn"] if len(matched_parcels) == 1 and matched_parcels[0].get("apn") else None

        return {
            "record_id": record.get("record_id"),
            "provided_details": self._provided_details(record),
            "linked_parcel_apn": linked,          # set when exactly one parcel matched
            "matched_parcels": matched_parcels,
            "parcel_count": len(matched_parcels),
            "confidence_score": confidence,
            "tier": tier,
            "tier_action": CONFIDENCE_THRESHOLDS["tier_actions"][tier],
            "signals_run": {k: v.get("status") for k, v in signal_results.items()},
            "flags": flags,
            "timestamp": datetime.utcnow().isoformat(),
        }

    def _collect_flags(self, signal_results: dict) -> list:
        """Collect all flags raised across all signals."""
        all_flags = []
        for signal_id, result in signal_results.items():
            for flag in result.get("flags", []):
                all_flags.append(f"[Signal {signal_id}] {flag}")
        return all_flags

    def run_batch(self, records: list) -> list:
        """Link a list of input records to parcels."""
        results = []
        for i, record in enumerate(records):
            logger.info(f"Processing record {i+1}/{len(records)}: {record.get('record_id')}")
            result = self.run(record)
            results.append(result)
        return results


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

# An input "record" is just whatever property details you have. Provide any
# subset of these fields; the pipeline uses the signals it has detail for.
# Recognized detail fields:
#   property_address, latitude/longitude, legal_description,
#   borrower_name/grantor_name/owner_name, instrument_number (or book/page),
#   subject_value (or assessed_value), plus context: state, county.
#
# The three samples below provide DIFFERENT details for the same kind of
# property to show that any sufficient detail set links to the right parcel.
SAMPLE_RECORDS = [
    {
        # Provided: a clean address + owner name.
        "record_id": "REC-001",
        "property_address": "1200 Main St, Dallas, TX 75201",
        "state": "TX", "county": "Dallas",
        "owner_name": "Acme Retail Holdings, LLC",
        "subject_value": 3_000_000,
    },
    {
        # Provided: a range address + a legal description (no owner).
        "record_id": "REC-002",
        "property_address": "4821-4835 N. Westheimer Rd Ste 200, Houston, TX 77027",
        "state": "TX", "county": "Harris",
        "legal_description": "Lots 1 and 2, Block 3, Westheimer Commons, together with "
                             "improvements thereon",
        "subject_value": 9_000_000,
    },
    {
        # Provided: ONLY coordinates + owner + a recording reference (no address).
        "record_id": "REC-003",
        "latitude": 41.8868, "longitude": -87.6300,
        "owner_name": "Loop Office Tower REIT Inc",
        "instrument_number": "2018-00450077",
        "state": "IL", "county": "Cook",
        "subject_value": 40_000_000,
    },
]


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(
        description="Link a record of property details to its assessor parcel(s)")
    parser.add_argument("--records", help="path to JSON file: list of detail records")
    args = parser.parse_args(argv)

    if args.records:
        with open(args.records, "r", encoding="utf-8") as fh:
            records = json.load(fh)
    else:
        records = SAMPLE_RECORDS

    agent = ParcelLinkageAgent()
    results = agent.run_batch(records)

    print("\n================ FINAL RESULTS ================")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
