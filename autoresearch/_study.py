"""The study's lifecycle: `init`, `step`, `loop`, `confirm`. Every stage is a check in code.

init     copies the instruments into experiments/, writes osaudit.toml, the exploration log and
         the report stub, commits, then measures the noise floor of the baseline (ledger line 0).
step     one attempt: an agent edits a fresh worktree, `ar` commits and gates the diff, runs it
         through `osaudit run --explore` on the explore data, keeps it (fast-forward) iff it beats
         the best by the threshold, and records it in the ledger whatever the outcome.
confirm  writes a pre-registration from the configuration and the ledger, commits it, and runs
         the best commit against the baseline on the held-out data through `osaudit run --prereg`.
"""

from __future__ import annotations

import math
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import _gate, _git, _ideas, _ledger, _run
from ._agents import backend as make_backend
from ._agents._payload import build as build_payload
from ._config import Config, load
from ._schema import url, validate
from ._toml import dumps, front_matter

EXPERIMENT = "autoresearch"
CONFIRM_RESULTS = "results/confirm.json"


class StudyError(RuntimeError):
    """The study is not in a state where the command can run (exit 2) ..."""


class Refused(RuntimeError):
    """... or the command ran and refused (exit 1)."""


@dataclass
class Verdict:
    decision: str
    comparison: dict[str, Any]
    prereg: str


def _clean(root: Path) -> None:
    d = _git.dirty(root)
    if d:
        raise StudyError(f"commit or remove first, the tree is not clean: {', '.join(d[:5])}")


def log_path(root: Path) -> str:
    logs = sorted((root / "explore").glob(f"*-{EXPERIMENT}.md"))
    if not logs:
        raise StudyError("no exploration log: run `ar init` first")
    return logs[0].relative_to(root).as_posix()


def osaudit_toml(cfg: Config, results: bool = False,
                 derive: list[dict[str, str]] | None = None) -> str:
    """osaudit.toml, owned by `ar`; `results` once results/ holds a file (a glob must match)."""
    files = {"files": ["results/*.json"]} if results else {}
    derived = "".join("\n[[numbers.derive]]\n" + dumps(d) for d in derive or [])
    return dumps({"schema": url("audit-v1")}) + (
        "\n[paper]\n" + dumps({"md": ["REPORT.md"]})
        + "\n[results]\n" + dumps({**files,
                                     "instruments": [_run.COMPARE, _run.SEARCH, *cfg.mutable]})
        + "\n[study]\n" + dumps({"prereg": "prereg", "explore": "explore",
                                 "experiments": "experiments", "results": "results"})
        + derived)


REPORT_STUB = "No results yet: `ar loop`, `ar confirm` and `ar report` write them.\n"


def init(root: Path) -> dict[str, Any] | None:
    """Prepare the study and measure the baseline; None when it already was (no-op)."""
    cfg = load(root)
    lines = _ledger.read(root)
    if lines:
        return None
    _clean(root)
    tracked = set(_git.ls_files(root, "HEAD"))
    for d in (cfg.explore, cfg.confirm):
        if d not in tracked:
            raise StudyError(f"{d} is not committed: data is pinned by its commit")
    (root / "experiments").mkdir(exist_ok=True)
    for name in ("ar_compare.py", "ar_search.py"):
        src = files("autoresearch").joinpath("templates", name).read_text()
        (root / "experiments" / name).write_text(src)
    (root / "osaudit.toml").write_text(osaudit_toml(cfg))
    if not (root / "REPORT.md").exists():
        (root / "REPORT.md").write_text(front_matter({"schema": url("document-v1")},
                                                     REPORT_STUB))
    log = f"explore/{date.today().isoformat()}-{EXPERIMENT}.md"
    fm = {"schema": url("exploration-log-v1"), "mode": "exploratory",
          "holdout": [cfg.confirm], "data_seen": [cfg.explore]}
    if problems := validate(fm, "exploration-log-v1"):
        raise StudyError("; ".join(problems))
    (root / "explore").mkdir(exist_ok=True)
    (root / log).write_text(front_matter(fm, "Forks: one [[attempts]] table per fork in "
                                             "`ar/ledger.toml`, written by `ar step`.\n"))
    _ideas.write_queue(root, [])
    commit = _git.commit_all(root, "ar init: instruments, osaudit.toml, exploration log")
    seeds = cfg.run("noise_seeds")
    out = _run.labelled(root, ["--explore", log], [cfg.explore], "ar/attempts/0.json",
                        _run.compare_argv(cfg, cfg.explore, seeds),
                        cfg.run_seconds * seeds + 60)
    if out.results is None:
        raise StudyError(f"baseline run {out.status}: {out.reason}")
    head = out.results["arms"]["head"]
    sd = float(head["sd"])
    threshold = max(cfg.min_delta, 2 * sd / math.sqrt(cfg.run("seeds_per_attempt")))
    line = _ledger.append(root, {
        "n": 0, "decision": "baseline", "base": commit, "commit": commit, "patch_id": None,
        "idea": None, "backend": None, "transcript": None, "results": "ar/attempts/0.json",
        "metric": float(head["mean"]), "best": None, "threshold": threshold, "noise_sd": sd,
        "reason": f"noise floor over {seeds} seeds"})
    _git.commit_all(root, "ar: baseline and noise floor")
    return line


def step(root: Path, agent: str | None = None) -> dict[str, Any]:
    """One attempt, recorded in the ledger whatever its outcome; returns its ledger line."""
    cfg = load(root)
    lines = _ledger.read(root)
    _ledger.baseline(lines)
    _clean(root)
    n, base = len(lines), _git.head(root)
    best, threshold = _ledger.best(lines), float(lines[0]["threshold"])
    queue = _ideas.queue(root)
    idea_id = queue[0] if queue else None
    idea = _ideas.load(root, idea_id) if idea_id else None
    be = make_backend(cfg, agent)
    entry: dict[str, Any] = {"n": n, "base": base, "commit": None, "patch_id": None,
                             "idea": idea_id, "backend": be.name, "transcript": None,
                             "results": None, "metric": None, "best": best,
                             "threshold": threshold}
    tmp = Path(tempfile.mkdtemp(prefix=f"ar-{root.resolve().name}-{n}-"))
    wt = tmp / "wt"
    _git.git(root, "worktree", "add", "-q", "--detach", str(wt), base)
    reply: dict[str, Any] = {}
    try:
        run = be.run(wt, build_payload(cfg, n, lines, idea, best, threshold),
                     int(cfg.agent.get("timeout_seconds", 900)))
        entry["transcript"], reply = run.transcript, run.reply
        decision, reason = _attempt(cfg, root, wt, base, lines, entry, run.ok, run.reason)
    finally:
        _git.git(root, "worktree", "remove", "--force", str(wt), check=False)
        shutil.rmtree(tmp, ignore_errors=True)
    if entry["commit"]:
        _git.git(root, "update-ref", f"refs/ar/attempts/{n}", entry["commit"])
    if idea_id:
        _ideas.start(root, idea_id, EXPERIMENT, f"attempt {n}: {decision}")
    proposed = reply.get("ideas") if isinstance(reply.get("ideas"), list) else []
    _, problems = _ideas.add(root, proposed or [], f"{_ledger.PATH}#{n}")
    if problems:
        reason += "; ideas refused: " + "; ".join(problems)
    line = _ledger.append(root, {**entry, "decision": decision, "reason": reason[:1000]})
    _git.commit_all(root, f"ar: attempt {n} {decision}")
    return line


def _attempt(cfg: Config, root: Path, wt: Path, base: str, lines: list[dict[str, Any]],
             entry: dict[str, Any], ran: bool, why: str) -> tuple[str, str]:
    if not ran:
        return "rejected", why
    commit = _git.commit_attempt(wt, cfg.mutable, f"ar: attempt {entry['n']}")
    if commit == base:
        return "rejected", "no change"
    entry["commit"], entry["patch_id"] = commit, _git.patch_id(root, base, commit)
    refusals = _gate.check(cfg, root, base, commit, lines) or _gate.guard(cfg, wt,
                                                                          cfg.run_seconds)
    if refusals:
        return "rejected", "; ".join(refusals)
    output = f"ar/attempts/{entry['n']}.json"
    out = _run.labelled(wt, ["--explore", log_path(root)], [cfg.explore], output,
                        _run.compare_argv(cfg, cfg.explore, cfg.run("seeds_per_attempt")),
                        cfg.run_seconds)
    if out.results is None:
        return out.status, out.reason
    value = _run.metric(out.results)
    entry["metric"] = value
    keep = _ledger.better(value, entry["best"], cfg.direction, entry["threshold"])
    if keep:
        _git.git(root, "merge", "-q", "--ff-only", commit)
    (root / output).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(wt / output, root / output)
    entry["results"] = output
    delta = value - entry["best"]
    why = f"delta {delta:+.6g} vs threshold {entry['threshold']:.6g}"
    return ("keep" if keep else "discard"), why


def plateaued(lines: list[dict[str, Any]], plateau: int | None) -> bool:
    if plateau is None:
        return False
    tail = [x["decision"] for x in lines[1:]][-plateau:]
    return len(tail) == plateau and "keep" not in tail


def loop(root: Path, iterations: int | None = None,
         agent: str | None = None) -> list[dict[str, Any]]:
    cfg = load(root)
    out = []
    for _ in range(iterations or cfg.iterations):
        if plateaued(_ledger.read(root), cfg.plateau):
            break
        out.append(step(root, agent))
    return out


def confirm(root: Path) -> Verdict:
    """Pre-register and run the confirmation of the best commit against the baseline."""
    cfg = load(root)
    lines = _ledger.read(root)
    origin = _ledger.baseline(lines)["base"]
    if (root / CONFIRM_RESULTS).exists():
        raise StudyError(f"{CONFIRM_RESULTS} exists: the study is confirmed already")
    if not any(x["decision"] == "keep" for x in lines):
        raise Refused("no kept attempt: nothing to confirm")
    _clean(root)
    best = _git.head(root)
    for path in _git.ls_files(root, origin):
        if cfg.is_mutable(path):
            dst = root / "arms" / "baseline" / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(_git.show(root, origin, path))
    seeds = cfg.run("confirm_seeds")
    m, d, a = cfg.metric, cfg.confirm, cfg.alpha
    prereg = f"prereg/{date.today().isoformat()}-{EXPERIMENT}.md"
    if (root / prereg).exists():
        raise StudyError(f"{prereg} exists")
    fm = {
        "schema": url("prereg-v1"), "mode": "confirmatory",
        "hypothesis": f"commit {best[:12]} (best of the search) has a better mean {m} "
                      f"({cfg.direction}) than the baseline {origin[:12]} on {d}",
        "null": f"the mean {m} of commit {best[:12]} is not better than the baseline's on {d}",
        "experiments": [_run.COMPARE], "data": [d],
        "statistic": f"one-sided exact paired sign-flip permutation test on the {seeds} "
                     f"per-seed differences of {m} (comparison.p_value of {CONFIRM_RESULTS})",
        "alpha": a, "m": 1, "correction": "none",
        "go": f"comparison.p_value < {a} and comparison.diff_mean > 0",
        "stop": f"comparison.p_value >= {a} or comparison.diff_mean <= 0",
        "disaster": "a run of either arm fails or prints no finite metric",
    }
    if problems := validate(fm, "prereg-v1"):
        raise StudyError("; ".join(problems))
    (root / prereg).parent.mkdir(exist_ok=True)
    (root / prereg).write_text(front_matter(fm, "Written by `ar confirm` from "
                                                "`autoresearch.toml` and `ar/ledger.toml`.\n"))
    argv = _run.compare_argv(cfg, d, seeds, "baseline=arms/baseline")
    refusals = _run.dry_run(root, prereg, [d], CONFIRM_RESULTS, argv)
    if refusals:  # nothing is committed: the registration is withdrawn before it exists
        _git.git(root, "checkout", "-q", "--", ".")
        _git.git(root, "clean", "-qfd", "--", "prereg", "arms")
        raise Refused("osaudit refuses the confirmation: " + " | ".join(refusals))
    _git.commit_all(root, "ar: pre-register the confirmation, baseline arm")
    out = _run.labelled(root, ["--prereg", prereg], [d], CONFIRM_RESULTS, argv,
                        cfg.run_seconds * seeds * 2 + 60)
    if out.results is None:
        raise Refused(f"confirmation {out.status}: {out.reason}")
    _git.commit_all(root, "ar: confirmation results")
    return Verdict(decision(out.results["comparison"], a), out.results["comparison"], prereg)


def decision(comparison: dict[str, Any], alpha: float) -> str:
    ok = comparison["p_value"] < alpha and comparison["diff_mean"] > 0
    return "GO" if ok else "STOP"
