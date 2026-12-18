"""A study's total compute budget: budget.total_seconds and budget.total_runs, against the
seconds and runs that the ledger records for every attempt (baselines included) and every
round confirmation. Claims' runs and the agent's own time are not counted."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _git, _ledger
from ._config import NAME, Config

KEYS = ("total_seconds", "total_runs")


class BudgetSpent(RuntimeError):
    """The study's budget is spent: `ar forever` stopped cleanly (exit 4)."""


@dataclass
class Spent:
    seconds: float
    runs: int


def spent(root: Path) -> Spent:
    rows = [*_ledger.read(root), *_ledger.tests(root)]
    return Spent(sum(float(x.get("seconds", 0)) for x in rows),
                 sum(int(x.get("runs", 0)) for x in rows))


def over(cfg: Config, root: Path) -> str | None:
    """Why the budget is spent, or None (no cap set, or room left)."""
    s, b = spent(root), cfg.raw["budget"]
    if "total_seconds" in b and s.seconds >= float(b["total_seconds"]):
        return f"budget spent: {s.seconds:.0f} s of budget.total_seconds {b['total_seconds']}"
    if "total_runs" in b and s.runs >= int(b["total_runs"]):
        return f"budget spent: {s.runs} runs of budget.total_runs {b['total_runs']}"
    return None


def registered(cfg: Config, root: Path) -> dict[str, Any]:
    """budget.total_* as the configuration had them at round 0's baseline (before the first
    attempt): a value changed since is an amendment."""
    lines = _ledger.read(root)
    if not lines:
        return {k: cfg.raw["budget"].get(k) for k in KEYS}
    try:
        raw = tomllib.loads(_git.show(root, lines[0]["commit"], NAME).decode())
    except (_git.GitError, tomllib.TOMLDecodeError, KeyError):
        return {}
    return {k: raw.get("budget", {}).get(k) for k in KEYS}


def status(cfg: Config, root: Path) -> dict[str, Any]:
    s, b = spent(root), cfg.raw["budget"]
    out: dict[str, Any] = {"seconds": round(s.seconds, 1), "runs": s.runs}
    was = registered(cfg, root)
    for k, used in (("total_seconds", s.seconds), ("total_runs", s.runs)):
        if k in b:
            out[k] = b[k]
            out[k.replace("total", "left")] = max(0, round(float(b[k]) - used, 1))
        if was and was.get(k) != b.get(k):
            out.setdefault("amended", {})[k] = was.get(k)
    stops = (tomllib.loads((root / _ledger.PATH).read_text()).get("stopped", [])
             if (root / _ledger.PATH).exists() else [])
    if stops:
        out["stopped"] = stops[-1]
    return out


def line(st: dict[str, Any]) -> str:
    parts = [f"spent {st['seconds']:g} s"
             + (f" of {st['total_seconds']} ({st['left_seconds']:g} s left)"
                if "total_seconds" in st else ""),
             f"{st['runs']} runs" + (f" of {st['total_runs']} ({st['left_runs']:g} left)"
                                     if "total_runs" in st else "")]
    for k, v in st.get("amended", {}).items():
        parts.append(f"budget.{k} amended after the first attempt (was {v})")
    if "stopped" in st:
        parts.append(f"stopped at {st['stopped']['at']}: {st['stopped'].get('detail', '')}")
    return "; ".join(parts)


def stop(root: Path, why: str) -> None:
    """Record in the ledger that the loop stopped for good, for the budget."""
    _ledger.append(root, {"reason": "budget", "detail": why}, table="stopped")
