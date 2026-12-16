"""Frozen: the task. Training rows are generated in code (stimuli of the instrument); held-out
rows are the two splits under data/ that autoresearch.toml names (one searched on, one held out
for the confirmation)."""

from __future__ import annotations

import json
import math
import random
from pathlib import Path


def target(x: float) -> float:
    return math.sin(3 * x) + 0.5 * x


def rows(n: int, seed: int) -> list[tuple[float, float]]:
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        x = rng.uniform(-1, 1)
        out.append((x, target(x) + rng.gauss(0, 0.1)))
    return out


def train_rows() -> list[tuple[float, float]]:
    return rows(200, 12345)


def load(path: str) -> list[tuple[float, float]]:
    return [(r["x"], r["y"]) for r in map(json.loads, Path(path).read_text().splitlines())]
