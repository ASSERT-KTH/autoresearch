"""Writes the toy's data, each split from its own seed (none is derived from another).

    python make_data.py                          # the explore split, once
    python make_data.py --holdout K --out PATH   # round K's held-out rows (data.holdout_command)
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import prepare


def write(path: Path, seed: int) -> None:
    lines = [json.dumps({"x": round(x, 6), "y": round(y, 6)}) for x, y in prepare.rows(100, seed)]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--holdout", type=int)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    if a.holdout is None:
        write(Path("data", "val.jsonl"), 1)
    else:
        write(a.out, 1000 + a.holdout)


if __name__ == "__main__":
    main()
