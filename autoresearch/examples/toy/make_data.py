"""Writes the toy's data, each split from its own seed (none is derived from another); a
held-out split from a random seed, so that no one can write it before it is drawn.

    python make_data.py                          # the explore split, once
    python make_data.py --holdout K --out PATH   # round K's held-out rows (data.holdout_command)
"""

from __future__ import annotations

import argparse
import json
import secrets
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
    else:  # a seed no one knows beforehand: the agent can read and run this file
        write(a.out, secrets.randbits(64))


if __name__ == "__main__":
    main()
