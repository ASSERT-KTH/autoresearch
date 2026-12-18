"""Merging the study's branch into a branch others move (`git.merge_into`), after each round.

The merge is made in a worktree of its own, holding the study's files only, never in a checkout
anyone uses: fetch `merge_into` from origin, merge the study's head into it (a fast-forward when
it did not move, else a merge commit) with the repository's hooks, and push, never forcing. A
push refused because `merge_into` moved meanwhile is retried on its new tip. A conflict, a
refusing hook or a refused push aborts: nothing is pushed, the worktree is removed, and `ar`
refuses (exit 1) with what to do.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from . import _git
from ._config import Config
from ._study import Refused

TRIES = 3  # pushes refused because merge_into moved, before giving up
MOVED = ("fetch first", "non-fast-forward", "stale info", "incorrect old value")


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=False)


def _tail(r: subprocess.CompletedProcess[str]) -> str:
    lines = [x for x in (r.stderr + r.stdout).splitlines() if x.strip()]
    return " | ".join(lines[-3:])[:400] or f"exit {r.returncode}"


def merge(cfg: Config, root: Path) -> str | None:
    """Merge the study's head into origin's `git.merge_into` and push it; the commit pushed,
    or None when there was nothing to merge. Refused when it cannot be done cleanly."""
    target = cfg.merge_into
    assert target is not None
    head, branch = _git.head(root), cfg.branch or _git.branch(root)
    remote = f"refs/remotes/origin/{target}"
    redo = "then run `ar forever` again: it merges before it starts the next round"
    for _ in range(TRIES):
        r = _run(root, "fetch", "-q", "origin", f"+refs/heads/{target}:{remote}")
        if r.returncode != 0:
            raise Refused(f"git fetch origin {target}: {_tail(r)}: nothing was merged")
        upstream = _git.git(root, "rev-parse", remote).strip()
        if _run(root, "merge-base", "--is-ancestor", head, upstream).returncode == 0:
            return None  # already in it
        tmp = Path(tempfile.mkdtemp(prefix="ar-merge-"))
        wt = tmp / "merge"
        try:
            _git.worktree(root, wt, upstream, cfg.prefix)
            who = [] if _git.git(wt, "config", "user.name", check=False).strip() else _git.IDENTITY
            m = _run(wt, *who, "merge", "--no-edit", "-m",
                     f"ar: merge {branch} into {target}", head)
            if m.returncode != 0:
                conflicts = _git.git(wt, "diff", "--name-only", "--diff-filter=U",
                                     check=False).split()
                _run(wt, "merge", "--abort")
                if conflicts:
                    raise Refused(
                        f"merging {branch} into {target} conflicts in {', '.join(conflicts[:5])}"
                        f": nothing was pushed. Merge origin/{target} into {branch} in the "
                        f"study's checkout, resolve, commit, {redo}")
                raise Refused(f"the merge of {branch} into {target} failed (the repository's "
                              f"hooks?): {_tail(m)}: nothing was pushed. Fix what it reports on "
                              f"{branch}, commit, {redo}")
            p = _run(wt, "push", "-q", "origin", f"HEAD:refs/heads/{target}")
            if p.returncode == 0:
                return _git.head(wt)
            if not any(x in p.stderr for x in MOVED):
                raise Refused(f"git push of the merge into {target} refused: {_tail(p)}: "
                              f"nothing was pushed. Fix it, {redo}")
        finally:
            _run(root, "worktree", "remove", "--force", str(wt))
            shutil.rmtree(tmp, ignore_errors=True)
            _run(root, "worktree", "prune")
    raise Refused(f"{target} moved under each of {TRIES} merges: nothing was pushed; {redo}")
