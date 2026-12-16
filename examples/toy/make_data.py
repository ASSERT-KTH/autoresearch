"""Writes the two held-out splits once, each from its own seed (neither is derived from the other).

They are then committed; `ar init` refuses data that is not.
"""

from __future__ import annotations

import json
from pathlib import Path

import prepare

for name, seed in (("val", 1), ("test", 2)):
    lines = [json.dumps({"x": round(x, 6), "y": round(y, 6)}) for x, y in prepare.rows(100, seed)]
    Path("data", f"{name}.jsonl").write_text("\n".join(lines) + "\n")
