"""The study's lifecycle: `init`, `step`, `loop`, `confirm`, `next_round`. Each stage is a check.

A study runs in rounds. Round k is the attempts after the k-th confirmation; it starts with a
baseline (the noise floor of the study branch's head) and ends with a confirmation on its own
held-out data, which nothing has read before.

init        copies the instruments into experiments/, writes osaudit.toml, the exploration log
            and the report stub, commits, then measures the baseline of round 0.
step        one attempt: an agent edits its own workspace (a fresh repository without the
            held-out data), `ar` copies the edit into a worktree, commits and gates it, runs it
            through `osaudit run --explore` on the explore data, keeps it (fast-forward) iff it
            beats the best by the round's threshold, and ledgers it whatever the outcome.
confirm     snapshots the best and the round's baseline, writes a pre-registration, checks it
            with osaudit's dry run, commits it, and runs best against baseline on the round's
            held-out data through `osaudit run --prereg`.
next_round  writes the next round's held-out data (data.holdout_command) and its baseline.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import _fdr, _gate, _git, _ideas, _ledger, _run, _vet, _workspace
from ._agents import backend as make_backend
from ._agents._payload import build as build_payload
from ._config import Config, load
from ._schema import url, validate
from ._toml import dumps, front_matter

EXPERIMENT = "autoresearch"
AGENT_FAILED = "agent failed: "  # the reason of an attempt the agent itself could not make
BROKEN = 3  # attempts in a row the agent itself failed: infrastructure, not research
NO_CHANGE = "no change"  # the agent left the files as they were: it had nothing to try


def confirm_results(k: int) -> str:
    return f"results/confirm-r{k}.json"


class StudyError(RuntimeError):
    """The study is not in a state where the command can run (exit 2) ..."""


class Refused(RuntimeError):
    """... or the command ran and refused (exit 1)."""


@dataclass
class Verdict:
    round: int
    decision: str
    comparison: dict[str, Any]
    prereg: str


def _clean(root: Path) -> None:
    """The study's checkout is on its branch and has no uncommitted change in the study."""
    cfg = load(root)
    on = _git.branch(root)
    if cfg.branch and on != cfg.branch:
        raise StudyError(f"the study's checkout is on {on}, git.branch is {cfg.branch}: run ar "
                         f"in a checkout of {cfg.branch} (git worktree add DIR {cfg.branch})")
    if cfg.merge_into and on == cfg.merge_into:
        raise StudyError(f"the study's checkout is on {on}, which git.merge_into names: give the "
                         "study a branch of its own (git.branch, git worktree add -b)")
    d = _git.dirty(root)
    if d:
        raise StudyError(f"commit or remove first, the tree is not clean: {', '.join(d[:5])}")


def log_path(root: Path) -> str:
    logs = sorted((root / "explore").glob(f"*-{EXPERIMENT}.md"))
    if not logs:
        raise StudyError("no exploration log: run `ar init` first")
    return logs[0].relative_to(root).as_posix()


def osaudit_toml(cfg: Config, depends: list[dict[str, Any]] | None = None) -> str:
    """osaudit.toml, owned by `ar`. Results files are declared once results/ holds one (a glob
    must match); each names the instruments it depends on (`depends`)."""
    files_ = {"files": ["results/*.json"]} if depends else {}
    tables = "".join("\n[[results.depends]]\n" + dumps(d) for d in depends or [])
    return dumps({"schema": url("audit-v1")}) + (
        "\n[paper]\n" + dumps({"md": ["REPORT.md"]})
        + "\n[results]\n" + dumps({**files_, "instruments": [
            _run.COMPARE, _run.SEARCH,
            *([CLAIM_INSTRUMENT] if (cfg.root / CLAIM_INSTRUMENT).exists() else [])]})
        + tables
        + "\n[study]\n" + dumps({"prereg": "prereg", "explore": "explore",
                                 "experiments": "experiments", "results": "results"}))


CLAIM_INSTRUMENT = "experiments/ar_claim.py"  # _claims.INSTRUMENT
REPORT_STUB = "No results yet: `ar loop`, `ar confirm` and `ar report` write them.\n"


def _write_log(root: Path, log: str, holdout: list[str], explore: str) -> None:
    fm = {"schema": url("exploration-log-v1"), "mode": "exploratory",
          "holdout": holdout, "data_seen": [explore]}
    if problems := validate(fm, "exploration-log-v1"):
        raise StudyError("; ".join(problems))
    (root / log).parent.mkdir(exist_ok=True)
    (root / log).write_text(front_matter(fm, "Forks: one [[attempts]] table per fork in "
                                             "`ar/ledger.toml`, written by `ar step`.\n"))


def _holdout(cfg: Config, root: Path, k: int) -> str:
    """The held-out data of round k, written by data.holdout_command when it is not there."""
    path = cfg.confirm_of(k)
    if not (root / path).exists():
        if not cfg.holdout_command:
            raise StudyError(f"{path} does not exist and no data.holdout_command writes it")
        argv = [a.replace("{round}", str(k)).replace("{path}", path)
                for a in cfg.holdout_command]
        r = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False)
        if r.returncode != 0 or not (root / path).is_file():
            raise StudyError(f"data.holdout_command did not write {path}: "
                             f"{(r.stderr or r.stdout).strip()[-300:]}")
    return path


def _measure_baseline(cfg: Config, root: Path, log: str, k: int) -> dict[str, Any]:
    lines = _ledger.read(root)
    n, head = len(lines), _git.head(root)
    seeds = cfg.run("noise_seeds")
    if missing := _run.unsupported(cfg):
        raise StudyError("; ".join(missing))
    output = f"ar/attempts/{n}.json"
    out = _run.labelled(root, ["--explore", log], [cfg.explore], output,
                        _run.compare_argv(cfg, cfg.explore, seeds),
                        cfg.run_seconds * seeds + 60)
    if out.results is None:
        raise StudyError(f"baseline run {out.status}: {out.reason}")
    arm = out.results["arms"]["head"]
    if breaches := _run.out_of_band(cfg, arm):
        raise StudyError(f"round {k} baseline: {'; '.join(breaches.values())}: the control "
                         "is wrong, or the metric is gamed already")
    sd = float(arm["sd"])
    threshold = max(cfg.min_delta, 2 * sd / math.sqrt(cfg.run("seeds_per_attempt")))
    line = _ledger.append(root, {
        "n": n, "round": k, "decision": "baseline", "base": head, "commit": head,
        "results": output, "metric": float(arm["mean"]), "threshold": threshold,
        "noise_sd": sd, "reason": f"round {k}: noise floor over {seeds} seeds",
        "seconds": round(out.seconds, 3), "runs": seeds})
    _git.commit_all(root, f"ar: round {k} baseline and noise floor")
    return line


def init(root: Path) -> dict[str, Any] | None:
    """Prepare the study and measure round 0's baseline; None when it already was (no-op)."""
    cfg = load(root)
    if _ledger.read(root):
        return None
    _clean(root)
    holdout = _holdout(cfg, root, 0)
    if cfg.explore not in set(_git.ls_files(root, "HEAD")):
        raise StudyError(f"{cfg.explore} is not committed: data is pinned by its commit")
    (root / "experiments").mkdir(exist_ok=True)
    for name in ("ar_compare.py", "ar_search.py"):
        src = files("autoresearch").joinpath("templates", name).read_text()
        (root / "experiments" / name).write_text(src)
    (root / "osaudit.toml").write_text(osaudit_toml(cfg))
    if not (root / "REPORT.md").exists():
        (root / "REPORT.md").write_text(front_matter({"schema": url("document-v1")},
                                                     REPORT_STUB))
    log = f"explore/{date.today().isoformat()}-{EXPERIMENT}.md"
    _write_log(root, log, [holdout], cfg.explore)
    _ideas.write_queue(root, [])
    _git.commit_all(root, "ar init: instruments, osaudit.toml, exploration log")
    return _measure_baseline(cfg, root, log, 0)


def step(root: Path, agent: str | None = None) -> dict[str, Any]:
    """One attempt, recorded in the ledger whatever its outcome; returns its ledger line."""
    cfg = load(root)
    lines = _ledger.read(root)
    base_line = _ledger.baseline(lines)
    _clean(root)
    n, base = len(lines), _git.head(root)
    best, threshold = _ledger.best(lines), float(base_line["threshold"])
    idea_id = _ideas.first(root, lambda x: _vet.launchable(cfg, root, x))
    idea = _ideas.load(root, idea_id) if idea_id else None
    be = make_backend(cfg, agent)
    entry: dict[str, Any] = {"n": n, "round": _ledger.round_of(base_line), "base": base,
                             "idea": idea_id, "backend": be.name, "best": best,
                             "threshold": threshold}
    tmp = Path(tempfile.mkdtemp(prefix=f"ar-{root.resolve().name}-{n}-"))
    top = tmp / "wt"
    wt = top / cfg.prefix  # the study's directory in a worktree of its whole repository
    _git.worktree(root, top, base, cfg.prefix)
    reply: dict[str, Any] = {}
    try:
        space = tmp / "agent"
        _workspace.make(wt, space, cfg.holdout_glob)
        run = be.run(space, build_payload(cfg, n, lines, idea, best, threshold),
                     int(cfg.agent.get("timeout_seconds", 900)))
        _workspace.sync_back(space, wt, cfg.holdout_glob)
        entry["transcript"], reply = run.transcript, run.reply
        decision, reason = _attempt(cfg, root, wt, base, lines, entry, run.ok, run.reason)
    finally:
        _git.git(root, "worktree", "remove", "--force", str(top), check=False)
        shutil.rmtree(tmp, ignore_errors=True)
        _git.git(root, "worktree", "prune", check=False)
    if entry.get("commit"):
        _git.git(root, "update-ref", f"{cfg.attempts_ref}/{n}", entry["commit"])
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
        return "rejected", f"{AGENT_FAILED}{why}"
    commit = _git.commit_attempt(wt, cfg.mutable, f"ar: attempt {entry['n']}")
    if commit == base:
        return "rejected", NO_CHANGE
    entry["commit"], entry["patch_id"] = commit, _git.patch_id(root, base, commit)
    refusals = _gate.check(cfg, root, base, commit, lines) or _gate.guard(cfg, wt,
                                                                          cfg.run_seconds)
    if refusals:
        return "rejected", "; ".join(refusals)
    if missing := _run.unsupported(cfg):
        return "rejected", "; ".join(missing) + " (`ar doctor`)"
    output = f"ar/attempts/{entry['n']}.json"
    out = _run.labelled(wt, ["--explore", log_path(root)], [cfg.explore], output,
                        _run.compare_argv(cfg, cfg.explore, cfg.run("seeds_per_attempt")),
                        cfg.run_seconds)
    entry["seconds"], entry["runs"] = round(out.seconds, 3), cfg.run("seeds_per_attempt")
    if out.results is None:
        return out.status, out.reason
    value = _run.metric(out.results)
    entry["metric"] = value
    (root / output).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(wt / output, root / output)
    entry["results"] = output
    keep = _ledger.better(value, entry["best"], cfg.direction, entry["threshold"])
    if keep and (breaches := _run.out_of_band(cfg, out.results["arms"]["head"])):
        return "rejected", "; ".join(breaches.values())  # a better metric that moved one
    if keep:
        _git.git(root, "merge", "-q", "--ff-only", commit)
    why = f"delta {value - entry['best']:+.6g} vs threshold {entry['threshold']:.6g}"
    return ("keep" if keep else "discard"), why


def loop(root: Path, iterations: int | None = None,
         agent: str | None = None) -> list[dict[str, Any]]:
    """Attempts until `iterations`, budget.plateau attempts of this loop in a row without a
    keep (each call searches afresh, so `ar forever` can always call it again), BROKEN
    attempts in a row the agent itself failed, or the study's budget spent."""
    from . import _budget

    cfg = load(root)
    out: list[dict[str, Any]] = []
    for _ in range(iterations or cfg.iterations):
        if _budget.over(cfg, root):
            break
        out.append(step(root, agent))
        tail = [x["decision"] for x in out][-(cfg.plateau or len(out) + 1):]
        if cfg.plateau and len(tail) == cfg.plateau and "keep" not in tail:
            break
        if broken(out):
            break
    return out


def broken(lines: list[dict[str, Any]]) -> bool:
    tail = [x["reason"] for x in lines[-BROKEN:]]
    return len(tail) == BROKEN and all(r.startswith(AGENT_FAILED) for r in tail)


def exhausted(cfg: Config, lines: list[dict[str, Any]]) -> bool:
    """The agent changed nothing in budget.plateau attempts in a row of this round."""
    tail = [x for x in _ledger.current(lines) if x["decision"] != "baseline"][-(cfg.plateau or 0):]
    return bool(cfg.plateau) and len(tail) == cfg.plateau and all(
        x["reason"] == NO_CHANGE for x in tail)


def kept_this_round(lines: list[dict[str, Any]]) -> bool:
    return any(x["decision"] == "keep" for x in _ledger.current(lines))


def _snapshot(cfg: Config, root: Path, commit: str, into: str) -> None:
    for path in _git.ls_files(root, commit):
        if cfg.is_mutable(path):
            dst = root / into / path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(_git.show(root, commit, path))


def confirm(root: Path) -> Verdict:
    """Pre-register and run the confirmation of this round's best against its baseline."""
    cfg = load(root)
    lines = _ledger.read(root)
    base_line = _ledger.baseline(lines)
    k = _ledger.round_of(base_line)
    output = confirm_results(k)
    if (root / output).exists():
        raise StudyError(f"{output} exists: round {k} is confirmed; `ar next` starts round "
                         f"{k + 1}")
    if not kept_this_round(lines):
        raise Refused(f"no kept attempt in round {k}: nothing to confirm")
    if missing := _run.unsupported(cfg):
        raise Refused("; ".join(missing))
    _clean(root)
    best, origin = _git.head(root), base_line["commit"]
    best_arm, base_arm = f"arms/r{k}-best", f"arms/r{k}-baseline"
    _snapshot(cfg, root, best, best_arm)
    _snapshot(cfg, root, origin, base_arm)
    seeds = cfg.run("confirm_seeds")
    m, d = cfg.metric, cfg.confirm_of(k)
    a, online = next_test(cfg, root)
    if not (root / d).is_file():
        raise StudyError(f"{d}, the held-out data of round {k}, does not exist")
    prereg = f"prereg/{date.today().isoformat()}-{EXPERIMENT}-r{k}.md"
    if (root / prereg).exists():
        raise StudyError(f"{prereg} exists")
    fm = {
        "schema": url("prereg-v1"), "mode": "confirmatory",
        "hypothesis": f"round {k}: commit {best[:12]} (best of the search, {best_arm}) has a "
                      f"better mean {m} ({cfg.direction}) than the round's baseline "
                      f"{origin[:12]} ({base_arm}) on {d}",
        "null": f"the mean {m} of {best_arm} is not better than that of {base_arm} on {d}",
        "experiments": [_run.COMPARE], "data": [d],
        "statistic": f"one-sided exact paired sign-flip permutation test on the {seeds} "
                     f"per-seed differences of {m} (comparison.p_value of {output})",
        "alpha": a, "m": 1, "correction": "none",
        "go": f"comparison.p_value < {a} and comparison.diff_mean > 0{_bands(cfg, ' and ')}",
        "stop": f"comparison.p_value >= {a} or comparison.diff_mean <= 0"
                f"{_bands(cfg, ' or not ')}",
        "disaster": "a run of either arm fails or prints no finite metric",
        **({"online_fdr": online} if online else {}),
    }
    if problems := validate(fm, "prereg-v1"):
        raise StudyError("; ".join(problems))
    (root / prereg).parent.mkdir(exist_ok=True)
    (root / prereg).write_text(front_matter(fm, "Written by `ar confirm` from "
                                                "`autoresearch.toml` and `ar/ledger.toml`.\n"))
    argv = _run.compare_argv(cfg, d, seeds, f"best={best_arm}", f"baseline={base_arm}")
    refusals = _run.dry_run(root, prereg, [d], output, argv)
    if refusals:  # nothing is committed: the registration is withdrawn before it exists
        _git.git(root, "checkout", "-q", "--", ".")
        _git.git(root, "clean", "-qfd", "--", "prereg", "arms")
        raise Refused("osaudit refuses the confirmation: " + " | ".join(refusals))
    _git.commit_all(root, f"ar: pre-register round {k}'s confirmation, its arms")
    out = _run.labelled(root, ["--prereg", prereg], [d], output, argv,
                        cfg.run_seconds * seeds * 2 + 60)
    if out.results is None:
        raise Refused(f"confirmation {out.status}: {out.reason}")
    verdict = decision(out.results["comparison"], a,
                       list(_run.out_of_band(cfg, out.results["arms"]["best"])))
    record_test(root, f"r{k}", a, float(out.results["comparison"]["p_value"]), verdict == "GO",
                output, {"seconds": round(out.seconds, 3), "runs": 2 * seeds})
    _git.commit_all(root, f"ar: round {k} confirmation results")
    return Verdict(k, verdict, out.results["comparison"], prereg)


def next_test(cfg: Config, root: Path) -> tuple[float, dict[str, Any] | None]:
    """The level of the study's next confirmatory test, and how it was set (None: fixed)."""
    if cfg.fdr == "none":
        return cfg.alpha, None
    done = _ledger.tests(root)
    a = _fdr.alpha_next([bool(t["rejected"]) for t in done], cfg.alpha, cfg.w0)
    return a, {"rule": "lord++", "test": len(done) + 1, "level": cfg.alpha, "w0": cfg.w0}


def record_test(root: Path, claim: str, alpha: float, p: float, rejected: bool,
                results: str, spent: dict[str, Any] | None = None) -> None:
    """A confirmatory test in the ledger; `spent`: its seconds and runs, when they count
    against the study's budget (a round's confirmation)."""
    _ledger.append(root, {"n": len(_ledger.tests(root)) + 1, "claim": claim, "alpha": alpha,
                          "p": p, "rejected": rejected, "results": results, **(spent or {})},
                   table="tests")


def alpha_of(root: Path, prereg: str) -> float:
    """The level a registration fixed (its front matter's alpha)."""
    text = (root / prereg).read_text()
    head = text.split("+++")[1] if text.startswith("+++") else ""
    return float(tomllib.loads(head)["alpha"])


def decision(comparison: dict[str, Any], alpha: float, breaches: list[str] | None = None) -> str:
    """GO when the best arm is better at level alpha and none of its controls left its band."""
    ok = comparison["p_value"] < alpha and comparison["diff_mean"] > 0 and not breaches
    return "GO" if ok else "STOP"


def _bands(cfg: Config, joint: str) -> str:
    """The controls' bands, for a pre-registration's go and stop: '' without controls."""
    return "".join(f"{joint}|arms.best.controls.{c['metric']}.mean - {c['expect']:g}| <= "
                   f"{c['tolerance']:g}" for c in cfg.controls)


def next_round(root: Path) -> dict[str, Any]:
    """Start round k+1 once round k is confirmed: its held-out data, then its baseline."""
    cfg = load(root)
    lines = _ledger.read(root)
    k = _ledger.round_of(_ledger.baseline(lines))
    if not (root / confirm_results(k)).exists():
        raise StudyError(f"round {k} is not confirmed yet: `ar confirm` first")
    if not cfg.rounds:
        raise Refused(f"round {k}'s held-out data is spent and data.confirm has no {{round}}: "
                      "declare data.confirm with {round} and data.holdout_command")
    _clean(root)
    path = _holdout(cfg, root, k + 1)
    log = log_path(root)
    _write_log(root, log, [cfg.confirm_of(i) for i in range(k + 2)], cfg.explore)
    _git.commit_all(root, f"ar: held-out data of round {k + 1}")
    if path not in set(_git.ls_files(root, "HEAD")):
        raise StudyError(f"{path} was not committed (is it ignored by .gitignore?)")
    return _measure_baseline(cfg, root, log, k + 1)
