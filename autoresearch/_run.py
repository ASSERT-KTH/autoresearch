"""Runs of the study's command, always through `osaudit run`, so every result has provenance.

The instrument is `experiments/ar_compare.py`, copied into the study by `ar init`: it runs the
command over seeds (and, for the confirmation, over a second arm) and prints one JSON object.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._config import Config

COMPARE = "experiments/ar_compare.py"
SEARCH = "experiments/ar_search.py"


@dataclass
class Outcome:
    status: str               # ok | crash | timeout
    results: dict[str, Any] | None
    reason: str
    seconds: float = 0.0      # wall time of the run, counted against budget.total_seconds


def osaudit() -> list[str]:
    """The osaudit command: the one installed next to this interpreter, else on PATH."""
    here = Path(sys.executable).parent / "osaudit"
    if here.exists():
        return [str(here)]
    found = shutil.which("osaudit")
    if not found:
        raise RuntimeError("osaudit is not installed (uv pip install osaudit)")
    return [found]


def compare_argv(cfg: Config, data: str, seeds: int, *arms: str) -> list[str]:
    """The instrument's command. A study whose instrument predates `--hide` (`ar init` before
    0.2.4) keeps running it as it is: `ar doctor` says so (doctor/instrument)."""
    argv = ["python3", COMPARE, "--data", data, "--seeds", str(seeds), "--metric", cfg.metric,
            "--direction", cfg.direction]
    for arm in arms:
        argv += ["--arm", arm]
    if isolates(cfg.root):
        argv += ["--hide", cfg.holdout_glob]
        if cfg.run_sandbox:
            argv += ["--isolate"]
            if confines(cfg.root):
                argv += ["--confine", *(x for s in cfg.run_share for x in ("--share", s))]
    if cfg.controls and controls(cfg.root):
        argv += [x for c in cfg.controls for x in ("--control", str(c["metric"]))]
    if (r := cfg.remote) and remotes(cfg.root):
        argv += ["--remote-host", r["host"], "--remote-workdir", r["workdir"],
                 "--remote-timeout", str(seeds * cfg.run_seconds)]
        argv += ["--remote-launch", r["launch"]] if r["launch"] else []
    return [*argv, "--", *cfg.command]


def remotes(root: Path) -> bool:
    """Whether the study's pinned instrument can run on a remote host ([run.remote])."""
    path = root / COMPARE
    return path.exists() and "--remote-host" in path.read_text()


def unsupported(cfg: Config) -> list[str]:
    """What the configuration asks and the pinned instrument cannot do: running it anyway
    would leave a keep unchecked, or run on this host what must run on another."""
    out = []
    if cfg.controls and not controls(cfg.root):
        out.append(f"{COMPARE} predates [[controls]]: no keep goes unchecked")
    if cfg.remote and not remotes(cfg.root):
        out.append(f"{COMPARE} predates [run.remote]: it would run here")
    return out


def controls(root: Path) -> bool:
    """Whether the study's pinned instrument reports control metrics ([[controls]])."""
    path = root / COMPARE
    return path.exists() and "--control" in path.read_text()


def out_of_band(cfg: Config, arm: dict[str, Any]) -> dict[str, str]:
    """The controls of `arm` (an instrument arm) outside expect ± tolerance: name -> reason."""
    out = {}
    for c in cfg.controls:
        mean = float(arm.get("controls", {}).get(c["metric"], {}).get("mean", math.nan))
        e, t = float(c["expect"]), float(c["tolerance"])
        if not abs(mean - e) <= t:
            out[str(c["name"])] = (f"control {c['name']}: {c['metric']} {mean:.6g} outside "
                                   f"{e:g} ± {t:g}")
    return out


def confines(root: Path) -> bool:
    """Whether the study's pinned instrument can cut a run's network and session bus."""
    path = root / COMPARE
    return path.exists() and "--confine" in path.read_text()


def isolates(root: Path) -> bool:
    """Whether the study's pinned instrument can hide held-out data from the runs."""
    path = root / COMPARE
    return path.exists() and "--isolate" in path.read_text()


def labelled(cwd: Path, label: list[str], inputs: list[str], output: str, cmd: list[str],
             timeout: float) -> Outcome:
    """`osaudit run LABEL --input ... -o OUTPUT -- CMD` in `cwd`, killed after `timeout` s."""
    argv = [*osaudit(), "run", *label]
    for i in inputs:
        argv += ["--input", i]
    argv += ["-o", output, "--", *cmd]
    (cwd / output).parent.mkdir(parents=True, exist_ok=True)
    start = time.monotonic()
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           check=False, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired:
        return Outcome("timeout", None, f"over {timeout:g} s", time.monotonic() - start)
    took = time.monotonic() - start
    if r.returncode != 0:
        lines = (r.stderr.strip() or r.stdout.strip()).splitlines()
        return Outcome("crash", None, " | ".join(lines[-3:])[:500] or f"exit {r.returncode}",
                       took)
    return Outcome("ok", json.loads((cwd / output).read_text()), "", took)


def dry_run(cwd: Path, prereg: str, inputs: list[str], output: str, cmd: list[str]) -> list[str]:
    """What `osaudit run --prereg` would refuse, checked before anything is committed or run."""
    argv = [*osaudit(), "run", "--prereg", prereg, "--dry-run"]
    for i in inputs:
        argv += ["--input", i]
    r = subprocess.run([*argv, "-o", output, "--", *cmd], cwd=cwd, capture_output=True,
                       text=True, check=False)
    if r.returncode == 0:
        return []
    return [x for x in (r.stdout + r.stderr).splitlines() if x.strip()] or [f"exit {r.returncode}"]


def metric(results: dict[str, Any]) -> float:
    return float(results["arms"]["head"]["mean"])
