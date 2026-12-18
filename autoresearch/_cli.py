"""The `ar` command line. Run in the root of a study (a git repository with autoresearch.toml).

    ar new toy DIR   a ready study (the toy example) in a new repository DIR
    ar doctor        what stops `ar forever` from running unattended; silent when ready
    ar init          instruments, osaudit.toml, exploration log; round 0's baseline
    ar vet [IDEA]    novelty before design: a reader checks the idea's claim, ar verifies its
                     quotes in the papers it fetches; launchable, rewritten or dropped
    ar step          one attempt: agent edit, gate, run through osaudit, keep or discard, ledger
    ar loop          steps until budget.iterations, or budget.plateau attempts without a keep
    ar confirm       pre-register and run the round's best vs its baseline on held-out data
    ar claim ID      test a registered claim (claims/ID.toml): a law over held-out points,
                     a contradiction of a paper, with a positive control and power, or a
                     predictor against baselines on items drawn after the registration
    ar recheck       rerun every judged claim with --param NAME=VALUE (e.g. another model);
                     a claim whose verdict flips is registered anew
    ar discover [K]  a GO round becomes a phenomenon; its child ideas are vetted, and the
                     surviving ones exported to [discovery] export
    ar report        results/search.json, ar/experiment.toml, REPORT.md; then osaudit
    ar next          the next round: fresh held-out data, a new baseline
    ar forever       vet, loop, confirm, report, push, next: until the question is exhausted
    ar service       install|print|status|uninstall `ar forever` as a systemd user service
    ar status        the compute spent (seconds, runs) and what budget.total_* leaves

Silent when there is nothing to say; one line per attempt; `--json` for objects.
Exit status: 0 done, 1 refused (a finding, nothing to confirm), 2 cannot run (configuration,
state), 3 crashed (an unexpected error: worth a retry), 4 budget spent (budget.total_*).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import traceback
from collections.abc import Sequence
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import (
    __version__,
    _budget,
    _claims,
    _doctor,
    _forever,
    _phenomena,
    _report,
    _service,
    _study,
    _vet,
)
from ._config import ConfigError
from ._git import GitError


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ar", description=__doc__.splitlines()[0],
                                epilog="\n".join(__doc__.splitlines()[2:]),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"ar {__version__}")
    p.add_argument("--root", type=Path, default=Path("."), help="the study (default: .)")
    p.add_argument("--json", action="store_true", help="print JSON instead of lines")
    sub = p.add_subparsers(dest="cmd", required=True)
    new = sub.add_parser("new", help="a ready study in a new repository")
    new.add_argument("example", choices=["toy"])
    new.add_argument("dir", type=Path)
    sub.add_parser("doctor", help="what stops `ar forever`; silent when ready")
    sub.add_parser("init", help="prepare the study and measure the baseline")
    vet = sub.add_parser("vet", help="check ideas' claims against the literature ([novelty])")
    vet.add_argument("idea", nargs="?", help="one idea id (default: the pending ones)")
    vet.add_argument("--agent", help="reader backend, overriding novelty.reader.backend")
    for name in ("step", "loop", "forever"):
        s = sub.add_parser(name, help={"step": "one attempt", "loop": "many attempts",
                                       "forever": "rounds without end"}[name])
        s.add_argument("--agent", help="backend name, instead of agent.backend")
        if name == "loop":
            s.add_argument("--iterations", type=int, help="instead of budget.iterations")
        if name == "forever":
            s.add_argument("--rounds", type=int, help="stop after this many confirmations")
            s.add_argument("--attempts", type=int, help="stop after this many attempts")
    sub.add_parser("confirm", help="pre-register and run the round's confirmation")
    cl = sub.add_parser("claim", help="test a registered claim (claims/ID.toml)")
    cl.add_argument("id")
    rc = sub.add_parser("recheck", help="rerun every judged claim with other parameters")
    rc.add_argument("--param", action="append", default=[], metavar="NAME=VALUE",
                    required=True)
    rc.add_argument("--label", help="names the results and new claims (default: the params)")
    dc = sub.add_parser("discover", help="a GO round becomes a phenomenon with vetted ideas")
    dc.add_argument("round", nargs="?", type=int)
    sub.add_parser("report", help="write the report, then audit the study")
    sub.add_parser("next", help="start the next round")
    svc = sub.add_parser("service", help="`ar forever` as a systemd user service")
    svc.add_argument("action", choices=["install", "print", "status", "uninstall"])
    sub.add_parser("status", help="compute spent and the budget left")
    return p


def main(argv: Sequence[str] | None = None) -> None:
    a = parser().parse_args(argv)
    try:
        code = _dispatch(a, a.root)
    except _budget.BudgetSpent as e:
        print(f"ar: {e}", file=sys.stderr)
        code = 4
    except (ConfigError, GitError, _study.StudyError, KeyError, ValueError, RuntimeError) as e:
        refused = isinstance(e, _study.Refused)
        print(f"ar: {e}", file=sys.stderr)
        code = 1 if refused else 2
    except Exception:  # noqa: BLE001  (an unexpected error: report it, exit 3, retry later)
        traceback.print_exc()
        code = 3
    sys.exit(code)


def _say(a: argparse.Namespace, x: dict[str, Any]) -> None:
    print(json.dumps(x) if a.json else _forever._line(x), flush=True)


def _new(a: argparse.Namespace) -> int:
    dst: Path = a.dir
    if dst.exists() and any(dst.iterdir()):
        raise _study.StudyError(f"{dst} exists and is not empty")
    src = files("autoresearch").joinpath("examples", a.example)
    shutil.copytree(str(src), dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    for cmd in (["init", "-q", "-b", "main"], ["add", "-A"]):
        subprocess.run(["git", "-C", str(dst), *cmd], check=True)
    r = subprocess.run(["git", "-C", str(dst), "commit", "-qm", f"{a.example} study"],
                       capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise _study.StudyError(f"git commit: {r.stderr.strip()} (set git user.name/email)")
    return 0


def _dispatch(a: argparse.Namespace, root: Path) -> int:
    if a.cmd == "new":
        return _new(a)
    if a.cmd == "doctor":
        found = _doctor.check(root)
        if a.json:
            print(json.dumps([asdict(f) for f in found]))
        else:
            for f in found:
                print(f.line())
        return 1 if found else 0
    if a.cmd == "service":
        if a.action == "print":
            print(_service.unit(root), end="")
        elif a.action == "install":
            print(_service.install(root))
        elif a.action == "status":
            print(_service.status(root))
        else:
            _service.uninstall(root)
        return 0
    if a.cmd == "status":
        from ._config import load
        st = _budget.status(load(root), root)
        print(json.dumps(st) if a.json else _budget.line(st))
        return 0
    if a.cmd == "init":
        line = _study.init(root)
        if line is not None and a.json:
            print(json.dumps(line))
        return 0
    if a.cmd == "vet":
        outcomes = ([_vet.vet(root, a.idea, a.agent)] if a.idea
                    else _vet.vet_pending(root, agent=a.agent))
        for o in outcomes:
            print(json.dumps(asdict(o)) if a.json else o.line(), flush=True)
        return 1 if any(o.status == "refused" for o in outcomes) else 0
    if a.cmd in ("step", "loop"):
        lines = ([_study.step(root, a.agent)] if a.cmd == "step"
                 else _study.loop(root, a.iterations, a.agent))
        for x in lines:
            _say(a, x)
        return 0
    if a.cmd == "confirm":
        v = _study.confirm(root)
        c = v.comparison
        print(json.dumps(asdict(v)) if a.json else
              f"round {v.round}: {v.decision}, diff_mean {c['diff_mean']:.6g}, "
              f"p {c['p_value']:.4g} over {c['n']} seeds ({v.prereg})")
        return 0
    if a.cmd == "claim":
        cv = _claims.run(root, a.id)
        print(json.dumps(asdict(cv)) if a.json else cv.line())
        return 0
    if a.cmd == "recheck":
        params = dict(x.partition("=")[::2] for x in a.param)
        rs = _claims.recheck(root, params, a.label)
        if a.json:
            print(json.dumps([asdict(r) for r in rs]))
        for r in [] if a.json else rs:
            print(r.line())
        return 0
    if a.cmd == "discover":
        d = _phenomena.discover(root, a.round)
        print(json.dumps(asdict(d)) if a.json else "\n".join(d.lines()))
        return 0
    if a.cmd == "next":
        line = _study.next_round(root)
        if a.json:
            print(json.dumps(line))
        return 0
    if a.cmd == "forever":
        verdicts = _forever.forever(root, a.rounds, a.agent, a.attempts,
                                    say=(lambda s: None) if a.json else
                                    (lambda s: print(s, flush=True)))
        if a.json:
            print(json.dumps([asdict(v) for v in verdicts]))
        return 0
    code, out = _report.report(root)
    if out:
        print(out)
    return 0 if code == 0 else 1
