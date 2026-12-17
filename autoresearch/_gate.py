"""The refusals an attempt meets before it runs: each a reason string, [] when it may run.

An attempt may change only files of the study's directory that match `surface.mutable` (never a
frozen or `ar`-owned path), add
no symlink, and differ from every earlier attempt (its base is always a commit of the study
branch, where only `ar` changes frozen files: the held-out data of a new round); the target's
guard command, if any, must pass in its worktree.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from . import _git
from ._config import Config


def check(cfg: Config, repo: Path, base: str, commit: str,
          lines: list[dict[str, Any]]) -> list[str]:
    out = []
    for status, top, mode in _git.changes(repo, base, commit):
        if not top.startswith(cfg.prefix):
            out.append(f"{top}: outside the study's directory {cfg.prefix} (status {status})")
            continue
        path = top[len(cfg.prefix):]
        if not cfg.is_mutable(path):
            out.append(f"{path}: not in surface.mutable (status {status})")
        elif mode == "120000":
            out.append(f"{path}: a symlink, which may point at a frozen file")
    pid = _git.patch_id(repo, base, commit)
    for x in lines:
        if pid and x.get("patch_id") == pid:
            out.append(f"the same diff as attempt {x['n']}")
            break
    return sorted(set(out))


def guard(cfg: Config, worktree: Path, timeout: int) -> list[str]:
    if not cfg.guard:
        return []
    try:
        r = subprocess.run(cfg.guard, cwd=worktree, capture_output=True, text=True,
                           timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [f"guard {' '.join(cfg.guard)}: {e}"]
    if r.returncode != 0:
        tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
        return [f"guard {' '.join(cfg.guard)} exited {r.returncode}: {tail[0][:200]}"]
    return []
