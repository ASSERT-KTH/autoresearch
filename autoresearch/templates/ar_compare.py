"""Run the study's command over seeds, for the working tree or for snapshot arms; print JSON.

Written into a study's `experiments/` by `ar init` and pinned there: it is the instrument of
every autoresearch run (noise floor, attempts, confirmation), so `osaudit run` records it.

    python experiments/ar_compare.py --data D --seeds N --metric M --direction max|min \
        [--arm NAME=DIR [--arm NAME=DIR]] -- CMD... ({seed} and {data} are substituted)

An arm runs on a copy of the tree with DIR's files laid over it; with fewer than two arms the
working tree itself is the arm "head". Two arms that are both snapshots make a result that
holds whatever the working tree becomes. Output: {"arms": {NAME: {"scores", "mean", "sd",
"n"}}} and, with two arms, "comparison": the paired per-seed differences (positive: the first
arm better), their mean, and the one-sided exact sign-flip permutation p-value. Standard
library only.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

SKIP = {".git", "ar", "results", "arms", "__pycache__", ".venv"}


def run_arm(cwd: Path, cmd: list[str], data: str, seeds: int, metric: str) -> list[float]:
    scores = []
    for seed in range(seeds):
        argv = [a.replace("{seed}", str(seed)).replace("{data}", data) for a in cmd]
        r = subprocess.run(argv, cwd=cwd, stdout=subprocess.PIPE, text=True, check=False)
        if r.returncode != 0:
            sys.exit(f"ar_compare: {' '.join(argv)} exited {r.returncode} in {cwd}")
        try:
            value = json.loads(r.stdout)[metric]
        except (ValueError, KeyError, TypeError):
            sys.exit(f"ar_compare: {' '.join(argv)} printed no JSON object with {metric!r}")
        if not isinstance(value, int | float) or not math.isfinite(value):
            sys.exit(f"ar_compare: {metric} = {value!r} is not a finite number")
        scores.append(float(value))
    return scores


def summary(scores: list[float]) -> dict[str, Any]:
    n = len(scores)
    mean = sum(scores) / n
    sd = math.sqrt(sum((s - mean) ** 2 for s in scores) / (n - 1)) if n > 1 else 0.0
    return {"scores": scores, "mean": mean, "sd": sd, "n": n}


def sign_flip_p(diffs: list[float]) -> float:
    """One-sided exact p: share of sign assignments whose mean is >= the observed mean."""
    observed = sum(diffs)
    total = hits = 0
    for signs in itertools.product((1, -1), repeat=len(diffs)):
        total += 1
        hits += sum(s * d for s, d in zip(signs, diffs, strict=True)) >= observed - 1e-12
    return hits / total


def overlay(root: Path, arm: Path, into: Path) -> None:
    for p in root.iterdir():
        if p.name in SKIP:
            continue
        dst = into / p.name
        shutil.copytree(p, dst, symlinks=True) if p.is_dir() else shutil.copy2(p, dst)
    for f in arm.rglob("*"):
        if f.is_file():
            dst = into / f.relative_to(arm)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--data", required=True)
    p.add_argument("--seeds", type=int, required=True)
    p.add_argument("--metric", required=True)
    p.add_argument("--direction", choices=("max", "min"), required=True)
    p.add_argument("--arm", action="append", default=[], metavar="NAME=DIR")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd or not 1 <= a.seeds <= 20 or len(a.arm) > 2:
        p.error("a command, 1 to 20 seeds, and at most two arms")
    root = Path.cwd()
    data = str((root / a.data).resolve())
    arms: dict[str, dict[str, Any]] = {}
    if len(a.arm) < 2:
        arms["head"] = summary(run_arm(root, cmd, data, a.seeds, a.metric))
    for spec in a.arm:
        name, _, rel = spec.partition("=")
        with tempfile.TemporaryDirectory() as tmp:
            overlay(root, root / rel, Path(tmp))
            arms[name] = summary(run_arm(Path(tmp), cmd, data, a.seeds, a.metric))
    out: dict[str, Any] = {"arms": arms}
    if len(arms) == 2:
        (first, x), (second, y) = arms.items()
        sign = 1 if a.direction == "max" else -1
        diffs = [sign * (h - o) for h, o in zip(x["scores"], y["scores"], strict=True)]
        out["comparison"] = {"arm": first, "against": second, "n": len(diffs),
                             "diff_mean": sum(diffs) / len(diffs), "p_value": sign_flip_p(diffs)}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
