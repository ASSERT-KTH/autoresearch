"""Merging into a moving branch (git.merge_into): in a worktree of its own, with the hooks,
never forced; a conflict, a refusing hook or a race end cleanly."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from autoresearch import _forever, _merge, _study
from autoresearch._config import ConfigError, load

from .conftest import Make, git, train

SUB = "studies/toy"
GIT = '\n[git]\nbranch = "ar/toy"\nmerge_into = "main"\n'


@dataclass
class Setup:
    remote: Path   # origin, a bare repository
    repo: Path     # the shared main checkout, on main: never touched by ar
    root: Path     # the study, in its own checkout of ar/toy
    other: Path    # someone else's clone, who moves main


def run(*argv: str) -> None:
    subprocess.run(argv, check=True, capture_output=True)


@pytest.fixture
def setup(make_study: Make, tmp_path: Path) -> Setup:
    root = make_study([{"write": {"train.py": train(DEGREE=3, EPOCHS=60)}}],
                      sub=SUB, **{"plateau = 8": "plateau = 1"})
    repo = root.parent.parent
    (root / "autoresearch.toml").write_text((root / "autoresearch.toml").read_text() + GIT)
    git(repo, "commit", "-qam", "the study merges into main")
    remote = tmp_path / "remote.git"
    run("git", "clone", "-q", "--bare", str(repo), str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "fetch", "-q", "origin")
    git(repo, "worktree", "add", "-q", "-b", "ar/toy", str(tmp_path / "study"), "main")
    other = tmp_path / "other"
    run("git", "clone", "-q", str(remote), str(other))
    git(other, "config", "user.name", "other")
    git(other, "config", "user.email", "other@localhost")
    return Setup(remote, repo, tmp_path / "study" / SUB, other)


def move_main(s: Setup, path: str = "other/data.txt", text: str = "moved\n") -> str:
    git(s.other, "pull", "-q", "--ff-only")
    (s.other / path).parent.mkdir(parents=True, exist_ok=True)
    (s.other / path).write_text(text)
    git(s.other, "add", "-A")
    git(s.other, "commit", "-qm", f"someone else edits {path}")
    git(s.other, "push", "-q", "origin", "main")
    return git(s.other, "rev-parse", "HEAD").strip()


def main_of(s: Setup) -> str:
    return git(s.remote, "rev-parse", "main").strip()


def worktrees(s: Setup) -> int:
    return git(s.repo, "worktree", "list").count("\n")


def test_forever_merges_each_round_into_a_moved_main(setup: Setup) -> None:
    s = setup
    theirs = move_main(s)
    repo_head = git(s.repo, "rev-parse", "HEAD")
    said: list[str] = []
    verdicts = _forever.forever(s.root, rounds=1, say=said.append)
    assert [v.decision for v in verdicts] == ["GO"]
    merged = main_of(s)
    parents = git(s.remote, "rev-list", "--parents", "-n1", merged).split()[1:]
    assert len(parents) == 2 and theirs in parents  # a merge commit: main had moved
    ours = git(s.remote, "rev-parse", "ar/toy").strip()  # the study branch was pushed first
    assert ours in parents
    assert not (s.root / "data/holdout-1.jsonl").exists() or (
        "holdout-1" not in git(s.remote, "ls-tree", "-r", "--name-only", merged))  # unspent
    assert git(s.repo, "rev-parse", "HEAD") == repo_head  # the shared checkout untouched
    assert worktrees(s) == 2  # the shared checkout and the study's: the merge's is gone


def test_fast_forward_when_main_did_not_move(setup: Setup) -> None:
    s = setup
    _study.init(s.root)
    head = git(s.root, "rev-parse", "HEAD").strip()
    assert _merge.merge(load(s.root), s.root) == head
    assert main_of(s) == head  # no merge commit
    assert _merge.merge(load(s.root), s.root) is None  # nothing left to merge


def test_conflict_is_refused_cleanly(setup: Setup) -> None:
    s = setup
    _study.init(s.root)
    before = move_main(s, f"{SUB}/REPORT.md", "someone else's report\n")
    with pytest.raises(_study.Refused, match=f"conflicts in {SUB}/REPORT.md"):
        _merge.merge(load(s.root), s.root)
    assert main_of(s) == before and worktrees(s) == 2
    assert git(s.root, "status", "--porcelain") == ""


def test_refusing_hook_is_refused_cleanly(setup: Setup) -> None:
    s = setup
    hook = s.repo / ".git" / "hooks" / "pre-merge-commit"
    hook.write_text("#!/bin/sh\necho 'the tests fail' >&2\nexit 1\n")
    hook.chmod(0o755)
    _study.init(s.root)
    before = move_main(s)
    with pytest.raises(_study.Refused, match="the tests fail"):
        _merge.merge(load(s.root), s.root)
    assert main_of(s) == before and worktrees(s) == 2


def test_a_race_is_retried_on_the_new_tip(setup: Setup) -> None:
    """main moves between the fetch and the push (a pre-push hook moves it, once): the push is
    refused, never forced, and the merge is made again on the new tip."""
    s = setup
    flag = s.repo / "raced"
    hook = s.repo / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\n[ -e {flag} ] && exit 0\ntouch {flag}\n"
                    "unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE\n"
                    f"cd {s.other} && git pull -q --ff-only && echo race > other/data.txt && "
                    "git commit -qam race && git push -q origin main\n")
    hook.chmod(0o755)
    _study.init(s.root)
    _merge.merge(load(s.root), s.root)
    raced = git(s.other, "rev-parse", "HEAD").strip()
    merged = main_of(s)
    assert git(s.remote, "merge-base", "--is-ancestor", raced, merged) == ""  # kept
    assert git(s.remote, "merge-base", "--is-ancestor",
               git(s.root, "rev-parse", "HEAD").strip(), merged) == ""


def test_resume_after_a_refused_merge(setup: Setup) -> None:
    s = setup
    move_main(s, f"{SUB}/notes.txt", "a file main added to the study\n")
    (s.root / "notes.txt").write_text("the study's own version\n")
    git(s.root, "add", "notes.txt")
    git(s.root, "commit", "-qm", "a clashing file")
    with pytest.raises(_study.Refused, match="conflicts"):
        _forever.forever(s.root, rounds=1, say=lambda _: None)
    assert (s.root / "results/confirm-r0.json").exists()  # confirmed, not yet merged
    git(s.root, "fetch", "-q", "origin")  # the operator resolves it on the study branch
    subprocess.run(["git", "-C", str(s.root), "merge", "-q", "-X", "ours", "origin/main"],
                   check=True, capture_output=True)
    _forever.resume(s.root)
    assert git(s.remote, "merge-base", "--is-ancestor", git(s.remote, "rev-parse", "ar/toy")
               .strip(), main_of(s)) == ""
    assert (s.root / "data/holdout-1.jsonl").exists()  # and the next round started


def test_branch_walls(setup: Setup, make_study: Make) -> None:
    s = setup
    with pytest.raises(_study.StudyError, match="is on main, git.branch is ar/toy"):
        _study.init(s.repo / SUB)  # the shared checkout, on main
    git(s.root, "checkout", "-q", "-b", "elsewhere")
    with pytest.raises(_study.StudyError, match="git.branch is ar/toy"):
        _study.init(s.root)
    text = (s.root / "autoresearch.toml").read_text()
    (s.root / "autoresearch.toml").write_text(text.replace('branch = "ar/toy"',
                                                           'branch = "main"'))
    with pytest.raises(ConfigError, match="merge_into is git.branch"):
        load(s.root)


def test_doctor_on_branches(setup: Setup) -> None:
    from autoresearch import _doctor
    s = setup
    rules = [f.rule for f in _doctor.check(s.repo / SUB)]  # the shared checkout, on main
    assert "doctor/branch" in rules
    assert "doctor/branch" not in [f.rule for f in _doctor.check(s.root)]  # known-positive
    assert "doctor/merge" not in [f.rule for f in _doctor.check(s.root)]
    git(s.repo, "remote", "set-url", "origin", str(s.remote.parent / "gone.git"))
    assert "doctor/merge" in [f.rule for f in _doctor.check(s.root)]
