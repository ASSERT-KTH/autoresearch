"""The `ar` command line. Run in the root of a study (a git repository with autoresearch.toml).

    ar init       instruments, osaudit.toml, exploration log; measure the baseline's noise floor
    ar step       one attempt: agent edit, gate, run through osaudit, keep or discard, ledger
    ar loop       steps until budget.iterations, or budget.plateau attempts without a keep
    ar confirm    pre-register and run best vs baseline on the held-out data: GO or STOP
    ar report     results/search.json, ar/experiment.toml, REPORT.md; then osaudit, silent if clean

Silent when there is nothing to say; one line per attempt; `--json` for objects.
Exit status: 0 done, 1 refused (a finding, nothing to confirm), 2 cannot run (configuration, state).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import __version__, _report, _study
from ._config import ConfigError
from ._git import GitError


def _line(x: dict[str, Any]) -> str:
    metric = f" {x['metric']:.6g}" if x.get("metric") is not None else ""
    return f"attempt {x['n']}: {x['decision']}{metric} ({x['reason']})"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ar", description=__doc__.splitlines()[0],
                                epilog="\n".join(__doc__.splitlines()[2:]),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"ar {__version__}")
    p.add_argument("--root", type=Path, default=Path("."), help="the study (default: .)")
    p.add_argument("--json", action="store_true", help="print JSON instead of lines")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="prepare the study and measure the baseline")
    for name in ("step", "loop"):
        s = sub.add_parser(name, help="one attempt" if name == "step" else "many attempts")
        s.add_argument("--agent", help="backend name, instead of agent.backend")
        if name == "loop":
            s.add_argument("--iterations", type=int, help="instead of budget.iterations")
    sub.add_parser("confirm", help="pre-register and run the confirmation")
    sub.add_parser("report", help="write the report, then audit the study")
    return p


def main(argv: Sequence[str] | None = None) -> None:
    a = parser().parse_args(argv)
    root: Path = a.root
    try:
        code = _dispatch(a, root)
    except (ConfigError, GitError, _study.StudyError, KeyError, ValueError) as e:
        print(f"ar: {e}", file=sys.stderr)
        code = 2
    except _study.Refused as e:
        print(f"ar: {e}", file=sys.stderr)
        code = 1
    sys.exit(code)


def _dispatch(a: argparse.Namespace, root: Path) -> int:
    if a.cmd == "init":
        line = _study.init(root)
        if line is not None and a.json:
            print(json.dumps(line))
        return 0
    if a.cmd in ("step", "loop"):
        lines = ([_study.step(root, a.agent)] if a.cmd == "step"
                 else _study.loop(root, a.iterations, a.agent))
        for x in lines:
            print(json.dumps(x) if a.json else _line(x))
        return 0
    if a.cmd == "confirm":
        v = _study.confirm(root)
        c = v.comparison
        print(json.dumps(asdict(v)) if a.json else
              f"{v.decision}: diff_mean {c['diff_mean']:.6g}, p {c['p_value']:.4g} "
              f"over {c['n']} seeds ({v.prereg})")
        return 0
    code, out = _report.report(root)
    if out:
        print(out)
    return 0 if code == 0 else 1
