"""The few git operations `ar` needs, as functions that raise GitError on failure."""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


IDENTITY = ["-c", "user.name=autoresearch", "-c", "user.email=autoresearch@localhost"]


def git(root: Path, *args: str, input: str | None = None, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                       input=input, check=False)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").strip()


def dirty(root: Path) -> list[str]:
    """Paths with uncommitted changes, untracked files included."""
    return [line[3:] for line in git(root, "status", "--porcelain").splitlines()]


def commit_all(root: Path, message: str) -> str:
    """Commit every change in `root` (untracked included); return HEAD. No change, no commit."""
    git(root, "add", "-A")
    if not _staged(root):
        return head(root)
    author = git(root, "config", "user.name", check=False).strip()
    git(root, *([] if author else IDENTITY), "commit", "-q", "-m", message)
    return head(root)


def commit_attempt(root: Path, globs: list[str], message: str) -> str:
    """Commit what an attempt changed: every tracked file, and new files matching `globs`.

    Other untracked files (byproducts of the agent's own runs: caches, logs) are left out, so
    they neither pollute the study nor get the attempt rejected. Returns HEAD.
    """
    git(root, "add", "-u")
    git(root, "add", "--", *(f":(glob){g}" for g in globs), check=False)
    if not _staged(root):
        return head(root)
    author = git(root, "config", "user.name", check=False).strip()
    git(root, *([] if author else IDENTITY), "commit", "-q", "-m", message)
    return head(root)


def _staged(root: Path) -> bool:
    r = subprocess.run(["git", "-C", str(root), "diff", "--cached", "--quiet"], check=False)
    return r.returncode != 0


def changes(root: Path, a: str, b: str) -> list[tuple[str, str, str]]:
    """(status, path, mode at b) of every file that differs between commits a and b.

    A rename or copy counts as a deletion and an addition, so both paths are judged.
    """
    out = []
    raw = git(root, "diff", "--raw", "--no-renames", "-z", a, b)
    parts = raw.split("\0")
    for meta, path in zip(parts[0::2], parts[1::2], strict=False):
        if not meta:
            continue
        fields = meta.lstrip(":").split()
        out.append((fields[4], path, fields[1]))
    return out


def patch_id(root: Path, a: str, b: str) -> str | None:
    diff = git(root, "diff", a, b)
    if not diff:
        return None
    out = git(root, "patch-id", "--stable", input=diff).split()
    return out[0] if out else None


def show(root: Path, commit: str, path: str) -> bytes:
    r = subprocess.run(["git", "-C", str(root), "show", f"{commit}:{path}"], capture_output=True,
                       check=False)
    if r.returncode != 0:
        raise GitError(f"{path} not at {commit[:12]}")
    return r.stdout


def ls_files(root: Path, commit: str) -> list[str]:
    return git(root, "ls-tree", "-r", "--name-only", commit).splitlines()
