"""Validation: precision/recall vs a curated gold set; regression gate."""
from .precision_gate import evaluate, gate
from .gold_dataset import load_gold

__all__ = ["evaluate", "gate", "load_gold"]
