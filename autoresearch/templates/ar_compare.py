"""Run the study's command over seeds, for the working tree or for snapshot arms; print JSON.

Written into a study's `experiments/` by `ar init` and pinned there: it is the instrument of
every autoresearch run (noise floor, attempts, confirmation), so `osaudit run` records it.

    python experiments/ar_compare.py --data D --seeds N --metric M --direction max|min \
        [--arm NAME=DIR [--arm NAME=DIR]] [--hide GLOB]... [--isolate [--confine]
        [--share net|dbus]...] [--control METRIC]... -- CMD...
    ({seed} and {data} are substituted)

An arm runs on a copy of the tree with DIR's files laid over it; with fewer than two arms the
working tree itself is the arm "head". With --hide, the head also runs on a copy, and no copy
holds a file matching GLOB but D itself: the held-out data of other rounds. With --isolate,
each run is under bubblewrap: the filesystem read-only but the copy (and ~/.cache), /tmp
empty, the working tree and the repository it belongs to out of sight, its own process
namespace (no parent's directory to reach through /proc). With --confine as well, a run has
no network and none of the user's session (/run and $XDG_RUNTIME_DIR: the D-Bus session bus,
docker, the ssh and gpg agents; ~/.ssh, ~/.gnupg; every socket an environment variable names)
but what --share names: `net`, the network; `dbus`, the session bus (the keyring), for a frozen
wrapper that runs the evaluation on a remote machine and waits for it. Two arms that are both
snapshots make a result that holds whatever the working tree becomes.

Each --control names another key the command prints, a control metric (e.g. the metric under
shuffled labels): every arm reports its summary under "controls", and a run that prints no
finite value for it fails like one that prints no metric.

Output: {"arms": {NAME: {"scores", "mean", "sd", "n"[, "controls": {METRIC: summary}]}}} and,
with two arms, "comparison": the
paired per-seed differences (positive: the first arm better), their mean, and the one-sided
exact sign-flip permutation p-value. Standard library only.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

SKIP = {".git", "ar", "results", "arms", "__pycache__", ".venv"}


def run_arm(cwd: Path, cmd: list[str], data: str, seeds: int, metric: str,
            jail: list[str], controls: tuple[str, ...] = ()) -> dict[str, list[float]]:
    """Per-seed values of `metric` and of each control, by key."""
    values: dict[str, list[float]] = {m: [] for m in (metric, *controls)}
    for seed in range(seeds):
        argv = [a.replace("{seed}", str(seed)).replace("{data}", data) for a in cmd]
        prefix = [*jail, "--bind", str(cwd), str(cwd), "--chdir", str(cwd), "--"] if jail else []
        r = subprocess.run([*prefix, *argv], cwd=cwd, stdout=subprocess.PIPE, text=True,
                           check=False)
        if r.returncode != 0:
            sys.exit(f"ar_compare: {' '.join(argv)} exited {r.returncode} in {cwd}")
        for m in values:
            try:
                value = json.loads(r.stdout)[m]
            except (ValueError, KeyError, TypeError):
                sys.exit(f"ar_compare: {' '.join(argv)} printed no JSON object with {m!r}")
            if not isinstance(value, int | float) or not math.isfinite(value):
                sys.exit(f"ar_compare: {m} = {value!r} is not a finite number")
            values[m].append(float(value))
    return values


def arm_summary(values: dict[str, list[float]], metric: str) -> dict[str, Any]:
    out = summary(values[metric])
    if controls := {m: summary(v) for m, v in values.items() if m != metric}:
        out["controls"] = controls
    return out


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


def overlay(root: Path, arm: Path | None, into: Path, hide: list[str], keep: str) -> None:
    def hidden(rel: str) -> bool:
        return rel != keep and any(fnmatch(rel, g) for g in hide)

    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if rel.parts[0] in SKIP or "__pycache__" in rel.parts or hidden(rel.as_posix()):
            continue
        dst = into / rel
        if p.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(p.readlink())
        elif p.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
        elif p.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    if arm is None:
        return
    for f in arm.rglob("*"):
        if f.is_file():
            dst = into / f.relative_to(arm)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)


def jail(root: Path, confine: bool = False, share: tuple[str, ...] = ()) -> list[str]:
    """bubblewrap arguments hiding the working tree, its repository and everything in /tmp;
    confined, also the network and the user's session, but what is shared. A socket on a
    read-only mount still accepts connections: the session bus reaches systemd, which starts
    a process outside the jail."""
    if not shutil.which("bwrap"):
        sys.exit("ar_compare: --isolate needs bwrap (bubblewrap)")
    argv = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs",
            "/tmp", "--unshare-pid", "--die-with-parent", "--setenv", "PYTHONDONTWRITEBYTECODE",
            "1"]
    out = {root.resolve()}
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       cwd=root, capture_output=True, text=True, check=False)
    if r.returncode == 0 and r.stdout.strip():
        common = Path(r.stdout.strip()).resolve()
        out |= {common, common.parent} if common.name == ".git" else {common}
    for d in sorted(out):
        if d.is_dir() and not d.is_relative_to("/tmp"):
            argv += ["--tmpfs", str(d)]
    cache = Path.home() / ".cache"
    if cache.is_dir():
        argv += ["--bind", str(cache), str(cache)]
    if confine:
        if "net" not in share:
            argv += ["--unshare-net"]
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        bus = runtime / "bus"
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
        argv += ["--unsetenv", "DBUS_SESSION_BUS_ADDRESS", "--tmpfs", "/run"]
        resolv = Path("/etc/resolv.conf").resolve()  # systemd-resolved keeps it in /run
        if "net" in share and resolv.is_relative_to("/run") and resolv.exists():
            argv += ["--ro-bind", str(resolv.parent), str(resolv.parent)]
        gone = [Path("/run"), Path("/tmp")]
        for d in (runtime, Path.home() / ".ssh", Path.home() / ".gnupg"):
            if d.is_dir() and not d.is_relative_to("/run"):
                argv += ["--tmpfs", str(d)]
                gone.append(d.resolve())
        for value in sorted(set(os.environ.values())):
            sock = Path(value.removeprefix("unix:path=").removeprefix("unix://").split(",")[0])
            if not sock.is_absolute():
                continue
            try:
                sock = sock.resolve(strict=True)
                if not stat.S_ISSOCK(sock.stat().st_mode):
                    continue
            except (OSError, ValueError, RuntimeError):
                continue
            if not any(sock.is_relative_to(g) for g in gone):
                argv += ["--ro-bind", "/dev/null", str(sock)]
        if "dbus" in share and bus.exists():
            argv += ["--bind", str(bus), str(bus), "--setenv", "DBUS_SESSION_BUS_ADDRESS",
                     address]
    return argv


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--data", required=True)
    p.add_argument("--seeds", type=int, required=True)
    p.add_argument("--metric", required=True)
    p.add_argument("--direction", choices=("max", "min"), required=True)
    p.add_argument("--arm", action="append", default=[], metavar="NAME=DIR")
    p.add_argument("--hide", action="append", default=[], metavar="GLOB")
    p.add_argument("--isolate", action="store_true")
    p.add_argument("--confine", action="store_true")
    p.add_argument("--share", action="append", default=[], choices=("net", "dbus"))
    p.add_argument("--control", action="append", default=[], metavar="METRIC")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args()
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd or not 1 <= a.seeds <= 20 or len(a.arm) > 2:
        p.error("a command, 1 to 20 seeds, and at most two arms")
    root = Path.cwd()
    inside = (root / a.data).resolve().is_relative_to(root.resolve())
    keep = (root / a.data).resolve().relative_to(root.resolve()).as_posix() if inside else ""
    walls = jail(root, a.confine, tuple(a.share)) if a.isolate else []
    specs: list[tuple[str, Path | None]] = [
        (n, root / r) for n, _, r in (s.partition("=") for s in a.arm)]
    if len(specs) < 2:
        specs.insert(0, ("head", None))
    arms: dict[str, dict[str, Any]] = {}
    for name, arm in specs:
        if arm is None and not (a.hide or a.isolate):
            data = str((root / a.data).resolve())
            arms[name] = arm_summary(run_arm(root, cmd, data, a.seeds, a.metric, [],
                                             tuple(a.control)), a.metric)
            continue
        with tempfile.TemporaryDirectory(prefix="ar-arm-") as tmp:
            overlay(root, arm, Path(tmp), a.hide, keep)
            data = str(Path(tmp) / keep) if inside else str((root / a.data).resolve())
            arms[name] = arm_summary(run_arm(Path(tmp), cmd, data, a.seeds, a.metric, walls,
                                             tuple(a.control)), a.metric)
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
