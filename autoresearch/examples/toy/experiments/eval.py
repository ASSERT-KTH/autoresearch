"""Frozen: the evaluator. `python experiments/eval.py --seed S DATA` prints {"score": -MSE}."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import prepare  # noqa: E402
import train  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("data")
    a = p.parse_args()
    w = train.fit(prepare.train_rows(), a.seed)
    held = prepare.load(a.data)
    mse = sum((train.predict(w, x) - y) ** 2 for x, y in held) / len(held)
    print(json.dumps({"score": -mse}))


if __name__ == "__main__":
    main()
