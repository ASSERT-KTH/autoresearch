"""`ar forever`: rounds without end. Search; once a round kept a commit, confirm it on the
round's held-out data, report, publish, and start the next round on fresh held-out data.

A round without a keep searches again (each `ar loop` stops at budget.plateau). The loop
stops only when it cannot go on honestly: a single-round study whose held-out data is spent,
or a report that osaudit does not pass (exit 1: a human must look).
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import _git, _ledger, _study
from ._config import load
from ._report import report

Say = Callable[[str], None]


def publish(root: Path) -> str | None:
    """Push the study branch and the attempts' refs to `origin`; why not, or None when done."""
    if _git.git(root, "remote", "get-url", "origin", check=False).strip() == "":
        return "no remote origin: the study is not published"
    branch = _git.git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    r = subprocess.run(["git", "-C", str(root), "push", "-q", "origin", f"HEAD:{branch}",
                        "refs/ar/attempts/*:refs/ar/attempts/*"],
                       capture_output=True, text=True, check=False)
    return None if r.returncode == 0 else f"git push: {r.stderr.strip()[-300:]}"


def forever(root: Path, rounds: int | None = None, agent: str | None = None,
            attempts: int | None = None,
            say: Say = lambda s: print(s, flush=True)) -> list[_study.Verdict]:
    """Run until `rounds` confirmations or `attempts` attempts were made (None: without end)."""
    _study.init(root)
    verdicts: list[_study.Verdict] = []
    made = 0
    while rounds is None or len(verdicts) < rounds:
        if attempts is not None and made >= attempts:
            break
        left = None if attempts is None else attempts - made
        for x in _study.loop(root, iterations=min(filter(None, [left, load(root).iterations])),
                             agent=agent):
            made += 1
            say(_line(x))
        if not _study.kept_this_round(_ledger.read(root)):
            continue
        v = _study.confirm(root)
        verdicts.append(v)
        say(f"round {v.round}: {v.decision}, diff_mean {v.comparison['diff_mean']:.6g}, "
            f"p {v.comparison['p_value']:.4g} ({v.prereg})")
        code, out = report(root)
        if code != 0:
            raise _study.Refused(f"osaudit does not pass the report:\n{out}")
        if (why := publish(root)) is not None:
            print(f"ar: {why}", file=sys.stderr)
        if not load(root).rounds:
            say(f"round {v.round} spent the held-out data, and data.confirm has no {{round}}: "
                "stopping")
            break
        _study.next_round(root)
    return verdicts


def _line(x: dict[str, Any]) -> str:
    metric = f" {x['metric']:.6g}" if x.get("metric") is not None else ""
    return f"attempt {x['n']}: {x['decision']}{metric} ({x['reason']})"
