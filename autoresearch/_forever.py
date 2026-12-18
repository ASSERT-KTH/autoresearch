"""`ar forever`: rounds without end. Search; once a round kept a commit, confirm it on the
round's held-out data, report, publish, and start the next round on fresh held-out data.

A round without a keep searches again (each `ar loop` stops at budget.plateau). The loop
stops only when it cannot go on honestly, or has nothing left to do: a question exhausted
(the agent changed nothing in budget.plateau attempts in a row; exit 0, after confirming what
the round kept), a single-round study whose held-out data is spent,
a report that osaudit does not pass (exit 1: a human must look), or an agent that failed
`_study.BROKEN` attempts in a row (exit 2: a broken installation, which no restart fixes).
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import _git, _ledger, _phenomena, _study, _vet
from ._config import load
from ._report import report

Say = Callable[[str], None]


def publish(root: Path) -> str | None:
    """Push the study branch and the attempts' refs to `origin`; why not, or None when done."""
    if _git.git(root, "remote", "get-url", "origin", check=False).strip() == "":
        return "no remote origin: the study is not published"
    branch = _git.git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    refs = load(root).attempts_ref
    r = subprocess.run(["git", "-C", str(root), "push", "-q", "origin", f"HEAD:{branch}",
                        f"{refs}/*:{refs}/*"],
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
        for o in _vet.vet_pending(root, agent=None):
            say(o.line())
        left = None if attempts is None else attempts - made
        for x in _study.loop(root, iterations=min(filter(None, [left, load(root).iterations])),
                             agent=agent):
            made += 1
            say(_line(x))
        lines = _ledger.read(root)
        if _study.broken(lines):
            raise _study.StudyError(f"the agent failed {_study.BROKEN} attempts in a row, last: "
                                    f"{lines[-1]['reason']} (see `ar doctor`)")
        done = _study.exhausted(load(root), lines)
        if done:
            reason = (f"question exhausted: the agent changed nothing in {load(root).plateau} "
                      "attempts in a row")
        if not _study.kept_this_round(lines):
            if done:
                say(reason)
                break
            continue
        v = _study.confirm(root)
        verdicts.append(v)
        say(f"round {v.round}: {v.decision}, diff_mean {v.comparison['diff_mean']:.6g}, "
            f"p {v.comparison['p_value']:.4g} ({v.prereg})")
        if v.decision == "GO" and "discovery" in load(root).raw:
            for line_ in _phenomena.discover(root, v.round).lines():
                say(line_)
        code, out = report(root)
        if code != 0:
            raise _study.Refused(f"osaudit does not pass the report:\n{out}")
        if (why := publish(root)) is not None:
            print(f"ar: {why}", file=sys.stderr)
        if not load(root).rounds:
            say(f"round {v.round} spent the held-out data, and data.confirm has no {{round}}: "
                "stopping")
            break
        if done:
            say(reason)
            break
        _study.next_round(root)
    return verdicts


def _line(x: dict[str, Any]) -> str:
    metric = f" {x['metric']:.6g}" if x.get("metric") is not None else ""
    return f"attempt {x['n']}: {x['decision']}{metric} ({x['reason']})"
