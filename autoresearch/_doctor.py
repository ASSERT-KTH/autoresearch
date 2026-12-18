"""`ar doctor`: is this repository ready to run `ar forever` unattended? One finding per
problem, each with its fix; nothing when ready. An agent setting a study up fixes findings
until the doctor is silent.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import _git, _lit, _run, _study, _vet, _workspace
from ._agents._claude_code import agent_env, bwrap_fix, bwrap_problem
from ._config import Config, ConfigError, load

OSAUDIT_MIN = (0, 8, 2)
PROBE_PAPER = "https://arxiv.org/html/1706.03762"
SCHEMA = "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/autoresearch-v1.json"


@dataclass
class Finding:
    rule: str
    message: str
    fix: str

    def line(self) -> str:
        return f"{self.rule}: {self.message} (fix: {self.fix})"


def check(root: Path) -> list[Finding]:
    out: list[Finding] = []
    if _git.git(root, "rev-parse", "--show-toplevel", check=False).strip() == "":
        return [Finding("doctor/git", f"{root} is not a git repository",
                        "git init && git add -A && git commit -m 'study'")]
    try:
        cfg = load(root)
    except ConfigError as e:
        return [Finding("doctor/config", str(e),
                        f"write autoresearch.toml, schema {SCHEMA} (example: `ar new toy DIR`)")]
    out += _branches(cfg, root)
    if dirty := _git.dirty(root):
        out.append(Finding("doctor/dirty", f"uncommitted: {', '.join(dirty[:5])}",
                           "commit or remove them: `ar` commits on top of a clean tree"))
    tracked = set(_git.ls_files(root, "HEAD")) if _git.git(root, "rev-parse", "-q", "--verify",
                                                           "HEAD", check=False) else set()
    for d in (cfg.explore, *([] if cfg.rounds else [cfg.confirm])):
        if d not in tracked:
            out.append(Finding("doctor/data", f"{d} is not committed", f"git add {d}; commit"))
    if not cfg.rounds:
        out.append(Finding("doctor/one-round", "data.confirm has no {round}: `ar forever` stops "
                           "after one confirmation, its held-out data spent",
                           'data.confirm = "data/holdout-{round}.<ext>" and data.holdout_command '
                           "writing fresh data for {round} at {path}"))
    out += _outside(cfg)
    if cfg.remote:
        out += _remote_probe(cfg, root)
    else:
        out += _run_probe(cfg.command, cfg.explore, cfg.metric, cfg.run_seconds, root)
    bwrap = bwrap_problem()
    if cfg.run_sandbox and bwrap:
        out.append(Finding("doctor/sandbox", f"{bwrap}: runs cannot be sandboxed",
                           f"{bwrap_fix()}, or set run.sandbox = false"))
    if (root / _run.COMPARE).exists() and cfg.run_sandbox and not _run.confines(root):
        out.append(Finding("doctor/instrument", f"{_run.COMPARE} predates run.sandbox_share: "
                           "runs keep the network and the session bus whatever it says",
                           "start a new study with `ar init` (the instrument is pinned)"))
    if (root / _run.COMPARE).exists() and not _run.isolates(root):
        out.append(Finding("doctor/instrument", f"{_run.COMPARE} predates held-out isolation: "
                           "an attempt's code can read every round's held-out data",
                           "start a new study with `ar init` (the instrument is pinned)"))
    if (root / _run.COMPARE).exists():
        out += [Finding("doctor/instrument", f"{x}: every attempt is rejected",
                        "start a new study with `ar init` (the instrument is pinned)")
                for x in _run.unsupported(cfg)]
    a, _ = _study.next_test(cfg, root)
    if 2.0 ** -cfg.run("confirm_seeds") >= a:
        need = math.ceil(-math.log2(a)) + 1
        out.append(Finding("doctor/power", f"the next confirmation tests at alpha {a:.3g}: "
                           f"{cfg.run('confirm_seeds')} seeds cannot get an exact sign-flip p "
                           "below it", f"run.confirm_seeds = {need} (or more)"))
    if "discovery" in cfg.raw:
        if cfg.novelty is None:
            out.append(Finding("doctor/discovery", "[discovery] vets every child idea, and "
                               "there is no [novelty] table", "add [novelty] (see README)"))
        export = cfg.discovery["export"]
        if export and not (root / export).resolve().parent.is_dir():
            out.append(Finding("doctor/discovery", f"discovery.export {export}: its parent "
                               "folder does not exist", "point it at the other project's "
                               "idea folder"))
    if cfg.rounds and cfg.holdout_command:
        out += _holdout_probe(cfg.holdout_command, root)
    out += _agent(cfg, root, "agent")
    if cfg.novelty is not None:
        out += _novelty(cfg, root)
    out += _osaudit()
    return out


def _novelty(cfg: Config, root: Path) -> list[Finding]:
    """The reader runs, its search commands answer, `ar` fetches a paper; every idea that
    passed a precheck still matches what `ar` verified."""
    out = [Finding("doctor/search", problem, "fix the command in novelty.search")
           for problem in _vet.search_probe(cfg)]
    try:
        _lit.fetch(PROBE_PAPER)
    except _lit.LitError as e:
        out.append(Finding("doctor/fetch", f"ar cannot fetch a paper: {e}",
                           "allow ar network access to arxiv.org"))
    found = _agent(cfg.reader(), root, "novelty.reader")
    out += [Finding("doctor/reader", f.message, f.fix) for f in found]
    for p in sorted((root / "ideas").glob("*.toml")):
        if p.name == "queue.toml":
            continue
        idea = tomllib.loads(p.read_text())
        if "verified" in idea.get("precheck", {}):
            for problem in _vet.check(root, idea):
                out.append(Finding("doctor/precheck", f"ideas/{p.name}: {problem}",
                                   f"ar vet {idea['id']} (a precheck is written by ar only)"))
    return out


def _outside(cfg: Config) -> list[Finding]:
    """A study in a subdirectory: its runs and its guard see the study's files only (a copy of
    them, in a worktree holding nothing else), so a command must not read the rest of the
    repository."""
    if not cfg.prefix:
        return []
    top = (cfg.root / ("../" * cfg.prefix.count("/"))).resolve()
    out = []
    for key, argv in (("run.command", cfg.command), ("guard.command", cfg.guard or [])):
        for arg in argv:
            p = Path(arg) if Path(arg).is_absolute() else cfg.root / arg
            if "/" in arg and p.exists() and p.resolve().is_relative_to(top) and not (
                    p.resolve().is_relative_to(cfg.root)):
                out.append(Finding("doctor/outside", f"{key} reads {arg}, outside the study's "
                                   f"directory {cfg.prefix}: its runs see the study's files only",
                                   "move it into the study (a frozen file)"))
    return out


def _branches(cfg: Config, root: Path) -> list[Finding]:
    """The checkout is on the study's branch, never on the one it is merged into; origin has
    that branch and answers (`ar forever` pushes and merges unattended)."""
    on = _git.branch(root)
    if cfg.branch and on != cfg.branch:
        return [Finding("doctor/branch", f"the study's checkout is on {on}, git.branch is "
                        f"{cfg.branch}", f"run ar in a checkout of {cfg.branch}: git worktree "
                        f"add DIR {cfg.branch}")]
    if not cfg.merge_into:
        return []
    if on == cfg.merge_into:
        return [Finding("doctor/branch", f"the study runs on {on}, the branch git.merge_into "
                        "names: others' commits would land under it",
                        f"a branch and a checkout of its own: git worktree add -b ar/<study> "
                        f"DIR {on}, and git.branch")]
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-remote", "--exit-code", "origin",
                            f"refs/heads/{cfg.merge_into}"], capture_output=True, text=True,
                           timeout=60, check=False, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess([], 1, "", "no answer in 60 s")
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1][:200]
        return [Finding("doctor/merge", f"origin has no branch {cfg.merge_into} that ar can "
                        f"reach: {tail}", "add the remote origin, with credentials that work "
                        "unattended, or remove git.merge_into")]
    return []


def _run_probe(command: list[str], data: str, metric: str, timeout: int,
               root: Path) -> list[Finding]:
    argv = [a.replace("{seed}", "0").replace("{data}", data) for a in command]
    fix = f"run.command must print one JSON object with a finite {metric!r}"
    try:
        r = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=timeout,
                           check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [Finding("doctor/run", f"{' '.join(argv)}: {e}", fix)]
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or [""])[-1][:200]
        return [Finding("doctor/run", f"{' '.join(argv)} exited {r.returncode}: {tail}", fix)]
    try:
        value = json.loads(r.stdout)[metric]
        if not isinstance(value, int | float) or not math.isfinite(value):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return [Finding("doctor/run", f"{' '.join(argv)} printed no finite {metric!r}", fix)]
    return []


def _remote_probe(cfg: Config, root: Path) -> list[Finding]:
    """One seed on the remote host, through the instrument exactly as a run goes there: ssh,
    the upload, the manifest check, the detached job, the poll and the fetch."""
    from importlib.resources import files

    pinned = root / _run.COMPARE
    instrument = pinned if _run.remotes(root) else Path(str(
        files("autoresearch").joinpath("templates", "ar_compare.py")))
    r = cfg.remote
    assert r is not None
    argv = ["python3", str(instrument), "--data", cfg.explore, "--seeds", "1", "--metric",
            cfg.metric, "--direction", cfg.direction, "--hide", cfg.holdout_glob,
            "--remote-host", r["host"], "--remote-workdir", r["workdir"],
            "--remote-timeout", str(cfg.run_seconds),
            *(["--remote-launch", r["launch"]] if r["launch"] else []),
            *(x for c in cfg.controls for x in ("--control", str(c["metric"]))),
            "--", *cfg.command]
    fix = (f"ssh {r['host']} must work without a prompt (BatchMode), with rsync, sha256sum and "
           f"the run's tools there; run.command must print a finite {cfg.metric!r}")
    try:
        p = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False,
                           timeout=cfg.run_seconds + 300)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [Finding("doctor/remote", f"one run on {r['host']}: {e}", fix)]
    if p.returncode != 0:
        tail = (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1][:300]
        return [Finding("doctor/remote", f"one run on {r['host']} failed: {tail}", fix)]
    return []


def _holdout_probe(command: list[str], root: Path) -> list[Finding]:
    """Held-out data the agent could write itself is no held-out data: `data.holdout_command`
    is frozen but readable, so two runs for the same round must not give the same bytes."""
    fix = ("draw the held-out data from a seed no one can know beforehand (os.urandom, "
           "secrets), or from observations made after the round starts")
    outs = []
    with tempfile.TemporaryDirectory(prefix="ar-doctor-") as tmp:
        for i in (1, 2):
            path = Path(tmp) / f"h{i}"
            argv = [a.replace("{round}", "999").replace("{path}", str(path)) for a in command]
            r = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False)
            if r.returncode != 0 or not path.is_file():
                tail = (r.stderr.strip().splitlines() or [""])[-1][:200]
                return [Finding("doctor/holdout", f"{' '.join(argv)} wrote no {path.name}: "
                                f"{tail}", "data.holdout_command must write {path}")]
            outs.append(path.read_bytes())
    if outs[0] == outs[1]:
        return [Finding("doctor/holdout", "data.holdout_command writes the same data twice: "
                        "the agent can run it and see every round's held-out data", fix)]
    return []


def _agent(cfg: Config, root: Path, key: str) -> list[Finding]:
    """The agent of `cfg` (`key`: agent or novelty.reader) is found, can be sandboxed, starts
    and makes one turn; [] for backends that run no program (scripted)."""
    agent = cfg.agent
    if agent["backend"] == "claude-code":
        exe = str(agent.get("binary", "claude"))
        missing = f"install Claude Code, or set {key}.binary"
    elif agent["backend"] == "command":
        args = agent.get("args") or []
        if not args:
            return [Finding("doctor/agent", "the command backend has no argv",
                            f'{key}.args = ["EXECUTABLE", ARGS...]')]
        exe = os.path.expanduser(str(args[0]))
        missing = f"install it, or fix {key}.args[0]"
    else:
        return []
    if not (shutil.which(exe, path=agent_env()["PATH"]) or Path(exe).is_file()):
        return [Finding("doctor/agent", f"{exe} not found", missing)]
    if agent.get("sandbox", True) and (bwrap := bwrap_problem()):
        return [Finding("doctor/sandbox", f"{bwrap}: the {key} cannot be sandboxed",
                        f"{bwrap_fix()}, or set {key}.sandbox = false")]
    if agent["backend"] == "claude-code" and (found := _agent_probe(exe)):
        return found
    return _agent_turn(cfg, root)


def _agent_probe(binary: str) -> list[Finding]:
    """`claude --version` in the environment the agent gets: a wrapper that cannot start
    fails here, not on every attempt."""
    fix = "set agent.binary to the Claude Code executable itself"
    try:
        r = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=60,
                           check=False, env=agent_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [Finding("doctor/agent", f"{binary} --version: {e}", fix)]
    if r.returncode != 0:
        tail = ((r.stderr or r.stdout).strip().splitlines() or [""])[-1][:200]
        return [Finding("doctor/agent", f"{binary} --version exited {r.returncode}: {tail}", fix)]
    return []


def _agent_turn(cfg: Config, root: Path) -> list[Finding]:
    """One real turn of the agent, sandboxed in a workspace as an attempt is (one small call
    to its API): what the sandbox forbids the agent, such as a write outside it, shows here."""
    from ._agents import backend
    from ._agents._claude_code import ClaudeCode

    be = backend(cfg)
    assert isinstance(be, ClaudeCode)  # claude-code, or command (a subclass)
    with tempfile.TemporaryDirectory(prefix="ar-doctor-") as tmp:
        space = Path(tmp) / "agent"
        _workspace.make(root, space, cfg.holdout_glob)
        why = be.probe(space)
    if why is None:
        return []
    fix = "add the directories it writes to agent.writable"
    if be.name == "claude-code":
        fix += ", or set agent.binary to the Claude Code executable itself"
    else:  # the sandbox has no session bus, hence no keyring
        fix += ", and the keyring keys it reads to agent.secrets"
    return [Finding("doctor/agent-turn", f"the agent cannot run in its sandbox: {why}", fix)]


def _osaudit() -> list[Finding]:
    fix = "uv pip install -U 'osaudit>=0.8.2' (next to ar)"
    try:
        r = subprocess.run([*_run.osaudit(), "--version"], capture_output=True, text=True,
                           check=False)
    except RuntimeError as e:
        return [Finding("doctor/osaudit", str(e), fix)]
    version = tuple(int(x) for x in r.stdout.split()[-1].split(".")[:3] if x.isdigit())
    if version < OSAUDIT_MIN:
        return [Finding("doctor/osaudit", f"osaudit {r.stdout.strip()} reads no signs", fix)]
    return []
