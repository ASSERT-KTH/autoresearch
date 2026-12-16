"""The agent's workspace: a fresh git repository holding the attempt's files, never the
held-out data, nor any history that holds it.

Tools that need a repository (git status, git diff, wrappers that refuse to start elsewhere)
work in it, and its single commit is the attempt's base: `git diff` shows the agent its own
edits. Afterwards `sync_back` copies what changed into `ar`'s worktree of the study, where
`ar` commits and judges it.
"""

from __future__ import annotations

import os
import shutil
from fnmatch import fnmatch
from pathlib import Path

from . import _git


def make(worktree: Path, into: Path, hidden_glob: str) -> None:
    into.mkdir(parents=True)
    for rel in _git.git(worktree, "ls-files", "-z").split("\0"):
        if not rel or fnmatch(rel, hidden_glob):
            continue
        src, dst = worktree / rel, into / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink():
            os.symlink(os.readlink(src), dst)
        elif src.is_file():
            shutil.copy2(src, dst)
    _git.git(into, "init", "-q", "-b", "main")
    _git.git(into, "add", "-A")
    _git.git(into, *_git.IDENTITY, "commit", "-q", "--no-verify", "-m", "attempt base")


def sync_back(workspace: Path, worktree: Path, hidden_glob: str) -> None:
    """Copy the files the agent changed, added or deleted into the worktree."""
    changed = _git.git(workspace, "diff", "--name-only", "-z", "HEAD").split("\0")
    added = _git.git(workspace, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    for rel in {*changed, *added} - {""}:
        if fnmatch(rel, hidden_glob):
            continue
        src, dst = workspace / rel, worktree / rel
        if dst.is_symlink() or dst.exists():
            if dst.is_dir() and not dst.is_symlink():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        if src.is_symlink():
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(src), dst)
        elif src.is_file():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
