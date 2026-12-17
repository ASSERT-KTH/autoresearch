"""The few git operations `ar` needs, as functions that raise GitError on failure.

A study is a directory of a repository, its root or a subdirectory. `root` is the study's
directory: what `ar` stages, commits and reports on is limited to it (pathspec `.`); paths are
relative to it, except those of `changes`, which are relative to the repository's top level so
that a change outside the study can be seen and refused.
"""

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


def prefix(root: Path) -> str:
    """The study's directory in its repository ("" at the top level, else "a/b/")."""
    return git(root, "rev-parse", "--show-prefix", check=False).strip()


def ref_ok(ref: str) -> bool:
    return subprocess.run(["git", "check-ref-format", ref], check=False).returncode == 0


def branch(root: Path) -> str:
    """The branch checked out in `root`, or "HEAD" when it is detached."""
    return git(root, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip() or "HEAD"


def dirty(root: Path) -> list[str]:
    """Paths of the study with uncommitted changes, untracked files included, relative to it."""
    n = len(prefix(root))
    return [line[3 + n:] for line in git(root, "status", "--porcelain", "--", ".").splitlines()]


def _commit(root: Path, message: str) -> None:
    """Commit what is staged in the study, and nothing staged elsewhere in the repository."""
    author = git(root, "config", "user.name", check=False).strip()
    git(root, *([] if author else IDENTITY), "commit", "-q", "-m", message, "--", ".")


def commit_all(root: Path, message: str) -> str:
    """Commit every change in `root` (untracked included); return HEAD. No change, no commit."""
    git(root, "add", "-A", "--", ".")
    if not _staged(root):
        return head(root)
    _commit(root, message)
    return head(root)


def commit_attempt(root: Path, globs: list[str], message: str) -> str:
    """Commit what an attempt changed: every tracked file, and new files matching `globs`.

    Other untracked files (byproducts of the agent's own runs: caches, logs) are left out, so
    they neither pollute the study nor get the attempt rejected. Returns HEAD.
    """
    git(root, "add", "-u", "--", ".")
    git(root, "add", "--", *(f":(glob){g}" for g in globs), check=False)
    if not _staged(root):
        return head(root)
    _commit(root, message)
    return head(root)


def _staged(root: Path) -> bool:
    r = subprocess.run(["git", "-C", str(root), "diff", "--cached", "--quiet", "--", "."],
                       check=False)
    return r.returncode != 0


def worktree(repo: Path, path: Path, commit: str, prefix: str) -> None:
    """A detached worktree of the whole repository at `commit`, holding only the files under
    `prefix` (all of them when it is ""): a study in a large repository is not copied whole.

    The other files are in the index, flagged skip-worktree and absent from the disk, so the
    worktree is clean, commits and merges keep them as they are, and no configuration of the
    repository changes (sparse checkout would turn on extensions.worktreeConfig for everyone).
    """
    if not prefix:
        git(repo, "worktree", "add", "-q", "--detach", str(path), commit)
        return
    git(repo, "worktree", "add", "-q", "--no-checkout", "--detach", str(path), commit)
    git(path, "read-tree", commit)
    others = [p for p in git(path, "ls-files", "-z").split("\0")
              if p and not p.startswith(prefix)]
    if others:
        git(path, "update-index", "-z", "--skip-worktree", "--stdin",
            input="\0".join(others) + "\0")
    git(path, "checkout-index", "-a")


def walls(root: Path) -> list[Path]:
    """What a sandbox masks so that nothing of the repository but the study's own copy is in
    sight: its git directory (whose objects hold every round's data), the main working tree,
    and, for a study in a subdirectory, the checkout it lives in."""
    out = [root / ".git"]
    if prefix(root):
        common = Path(git(root, "rev-parse", "--path-format=absolute",
                          "--git-common-dir").strip())
        top = Path(git(root, "rev-parse", "--show-toplevel").strip())
        out = [common, *([common.parent] if common.name == ".git" else []), top]
    return list(dict.fromkeys(out))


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
    r = subprocess.run(["git", "-C", str(root), "show", f"{commit}:./{path}"],
                       capture_output=True, check=False)
    if r.returncode != 0:
        raise GitError(f"{path} not at {commit[:12]}")
    return r.stdout


def ls_files(root: Path, commit: str) -> list[str]:
    """The study's files at `commit`, relative to its directory."""
    return git(root, "ls-tree", "-r", "--name-only", commit).splitlines()
