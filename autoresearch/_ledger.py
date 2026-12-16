"""`ar/ledger.jsonl`: one attempt-v1 object per line, the baseline first, never rewritten."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._schema import url, validate

PATH = "ar/ledger.jsonl"


def read(root: Path) -> list[dict[str, Any]]:
    p = root / PATH
    if not p.exists():
        return []
    return [json.loads(s) for s in p.read_text().splitlines() if s.strip()]


def append(root: Path, entry: dict[str, Any]) -> dict[str, Any]:
    line = {"schema": url("attempt-v1"), **entry,
            "at": datetime.now(UTC).isoformat(timespec="seconds")}
    problems = validate(line, "attempt-v1")
    if problems:
        raise ValueError("attempt-v1: " + "; ".join(problems))
    p = root / PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(line, sort_keys=True) + "\n")
    return line


def baseline(lines: list[dict[str, Any]]) -> dict[str, Any]:
    if not lines or lines[0]["decision"] != "baseline":
        raise ValueError(f"{PATH}: no baseline line; run `ar init` first")
    return lines[0]


def best(lines: list[dict[str, Any]]) -> float:
    kept = [x for x in lines if x["decision"] in ("baseline", "keep")]
    return float(kept[-1]["metric"])


def better(new: float, old: float, direction: str, threshold: float) -> bool:
    return new - old > threshold if direction == "max" else old - new > threshold
