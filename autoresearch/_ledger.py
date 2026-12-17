"""`ar/ledger.toml` (ledger-v1): one [[attempts]] table per attempt, the baseline first, and one
[[tests]] table per confirmatory test, in order: the false-discovery budget's history (_fdr).

Appended, never rewritten: an attempt's table is added at the end of the file, and the whole
file is validated before it is written. A field without a value is absent (TOML has no null).
"""

from __future__ import annotations

import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ._schema import url, validate
from ._toml import dumps

PATH = "ar/ledger.toml"


def read(root: Path) -> list[dict[str, Any]]:
    p = root / PATH
    if not p.exists():
        return []
    return list(tomllib.loads(p.read_text())["attempts"])


def tests(root: Path) -> list[dict[str, Any]]:
    p = root / PATH
    return list(tomllib.loads(p.read_text()).get("tests", [])) if p.exists() else []


def append(root: Path, entry: dict[str, Any], table: str = "attempts") -> dict[str, Any]:
    attempt = {k: v for k, v in entry.items() if v is not None}
    attempt["at"] = datetime.now(UTC).isoformat(timespec="seconds")
    p = root / PATH
    head = p.read_text() if p.exists() else dumps({"schema": url("ledger-v1")})
    text = head + dumps({table: [attempt]})
    problems = validate(tomllib.loads(text), "ledger-v1")
    if problems:
        raise ValueError("ledger-v1: " + "; ".join(problems))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return attempt


def baseline(lines: list[dict[str, Any]]) -> dict[str, Any]:
    """The baseline of the current round (the last one)."""
    if not lines or lines[0]["decision"] != "baseline":
        raise ValueError(f"{PATH}: no baseline; run `ar init` first")
    return [x for x in lines if x["decision"] == "baseline"][-1]


def round_of(x: dict[str, Any]) -> int:
    return int(x.get("round", 0))


def current(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The attempts of the current round, its baseline first."""
    start = max(i for i, x in enumerate(lines) if x["decision"] == "baseline")
    return lines[start:]


def best(lines: list[dict[str, Any]]) -> float:
    kept = [x for x in lines if x["decision"] in ("baseline", "keep")]
    return float(kept[-1]["metric"])


def better(new: float, old: float, direction: str, threshold: float) -> bool:
    return new - old > threshold if direction == "max" else old - new > threshold
