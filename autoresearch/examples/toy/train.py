"""Mutable: the model. The search edits this file only."""

from __future__ import annotations

import random

DEGREE = 1
EPOCHS = 30
LR = 0.05


def features(x: float) -> list[float]:
    return [x**k for k in range(DEGREE + 1)]


def fit(rows: list[tuple[float, float]], seed: int) -> list[float]:
    rng = random.Random(seed)
    w = [rng.gauss(0, 0.5) for _ in range(DEGREE + 1)]
    order = list(rows)
    for _ in range(EPOCHS):
        rng.shuffle(order)
        for x, y in order:
            f = features(x)
            err = sum(a * b for a, b in zip(w, f, strict=True)) - y
            w = [a - LR * err * b for a, b in zip(w, f, strict=True)]
    return w


def predict(w: list[float], x: float) -> float:
    return sum(a * b for a, b in zip(w, features(x), strict=True))
