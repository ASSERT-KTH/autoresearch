"""The payload an agent gets: built by code from the study's structured state, nothing else.

The prompt is the payload as JSON behind a fixed header derived from it; no prompt file exists.
"""

from __future__ import annotations

import json
from typing import Any

from .._config import Config
from . import REPLY_SCHEMA

HISTORY = 20


def build(cfg: Config, n: int, lines: list[dict[str, Any]], idea: dict[str, Any] | None,
          best: float, threshold: float) -> dict[str, Any]:
    keep = ("n", "decision", "metric", "idea", "reason")
    return {
        "attempt": n,
        "objective": cfg.raw["objective"],
        "best": best,
        "keep_threshold": threshold,
        "editable": cfg.mutable,
        "frozen": cfg.frozen,
        "measure": {"command": cfg.command, "data": cfg.explore},
        "history": [{k: x.get(k) for k in keep} for x in lines[-HISTORY:]],
        "idea": idea,
        "reply_schema": REPLY_SCHEMA,
    }


def prompt(payload: dict[str, Any]) -> str:
    o = payload["objective"]
    header = (
        f"Automated research loop, attempt {payload['attempt']}. "
        f"Edit only files matching {payload['editable']} in the current directory so that "
        f"`{o['metric']}` ({o['direction']}) beats {payload['best']:.6g} by more than "
        f"{payload['keep_threshold']:.3g} when `measure.command` runs on `measure.data`. "
        "Do not commit. End with one JSON object matching `reply_schema`. Payload:\n"
    )
    return header + json.dumps(payload, indent=1)
