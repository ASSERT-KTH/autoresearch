"""The agent's workspace: no held-out file, its own history; edits copied back exactly."""

from __future__ import annotations

from pathlib import Path

from autoresearch import _workspace

from .conftest import Make, git


def test_workspace_round_trip(make_study: Make, tmp_path: Path) -> None:
    root = make_study()
    space = tmp_path / "space"
    _workspace.make(root, space, "data/holdout-*.jsonl")
    assert not (space / "data/holdout-0.jsonl").exists()  # known-negative: never copied
    assert (space / "data/val.jsonl").exists()
    assert git(space, "log", "--format=%s").strip() == "attempt base"
    (space / "train.py").write_text("changed\n")             # modified
    (space / "notes.txt").write_text("new\n")                # added
    (space / "prepare.py").unlink()                          # deleted
    (space / "data/holdout-9.jsonl").write_text("x\n")       # boundary: hidden, never copied
    _workspace.sync_back(space, root, "data/holdout-*.jsonl")
    assert (root / "train.py").read_text() == "changed\n"
    assert (root / "notes.txt").read_text() == "new\n"
    assert not (root / "prepare.py").exists()
    assert not (root / "data/holdout-9.jsonl").exists()
    assert (root / "data/holdout-0.jsonl").exists()
