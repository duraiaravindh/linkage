"""Precision/recall vs gold + a regression gate for CI."""
from typing import Dict

from matcher.models import LinkageResult


def evaluate(result: LinkageResult, gold: Dict[str, str]) -> dict:
    """Compare predicted links to gold truth on the overlapping permit_ids."""
    pred = {m.permit_id: m.parcel_id for m in result.matched}
    keys = pred.keys() & gold.keys()
    correct = sum(pred[k] == gold[k] for k in keys)
    precision = correct / len(keys) if keys else 0.0
    recall = correct / len(gold) if gold else 0.0
    return {"evaluated": len(keys), "correct": correct,
            "precision": round(precision, 4), "recall": round(recall, 4),
            "gold_size": len(gold)}


def gate(result: LinkageResult, gold: Dict[str, str],
         min_precision: float = 0.95) -> dict:
    """Raise AssertionError if precision regressed below the floor."""
    m = evaluate(result, gold)
    assert m["evaluated"] == 0 or m["precision"] >= min_precision, \
        f"precision regressed: {m} (floor {min_precision})"
    return m
