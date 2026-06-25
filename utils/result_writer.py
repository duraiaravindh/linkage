"""
Writes final linkage results to a JSONL output file (one result per line)
and echoes a compact summary to stdout.
"""

from __future__ import annotations

import json
import os
from datetime import datetime


class ResultWriter:
    def __init__(self, out_dir: str = "output"):
        self.out_dir = out_dir
        os.makedirs(self.out_dir, exist_ok=True)
        stamp = datetime.utcnow().strftime("%Y%m%d")
        self.path = os.path.join(self.out_dir, f"linkage_results_{stamp}.jsonl")

    @staticmethod
    def _default(o):
        if isinstance(o, set):
            return sorted(o)
        return str(o)

    def write(self, result: dict) -> None:
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(result, default=self._default) + "\n")
