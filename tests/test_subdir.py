"""A study in a subdirectory of a repository: its paths, commits, refs, worktrees, workspace and
sandbox walls are the study's directory, never the rest of the repository."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from autoresearch import _gate, _git, _ledger, _study, _workspace
from autoresearch._config import ConfigError, load
from autoresearch._report import report
from autoresearch._run import osaudit

from .conftest import Make, git

SUB = "studies/toy"


def touched(repo: Path, since: str) -> set[str]:
    out = git(repo, "log", "--format=", "--name-only", f"{since}..HEAD")
    return {x for x in out.splitlines() if x}


def test_full_study_in_a_subdirectory(make_study: Make, script3: list[dict[str, Any]]) -> None:
    root = make_study(script3, sub=SUB)
    repo = root.parent.parent
    start = git(repo, "rev-parse", "HEAD").strip()
    (repo / "README.md").write_text("someone else's uncommitted edit\n")  # not the study's
    (root / "notes.txt").write_text("x")
    assert _git.dirty(root) == ["notes.txt"]  # the study's own, relative to it
    (root / "notes.txt").unlink()
    _study.init(root)
    lines = _study.loop(root, iterations=4)
    assert [x["decision"] for x in lines] == ["keep", "discard", "rejected", "rejected"]
    assert "not in surface.mutable" in lines[2]["reason"]
    assert git(repo, "rev-parse", f"refs/ar/{SUB}/attempts/1").strip() == lines[0]["commit"]
    assert git(repo, "for-each-ref", "refs/ar/attempts").strip() == ""  # namespaced per study
    verdict = _study.confirm(root)
    assert verdict.decision == "GO"
    code, out = report(root)
    assert (code, out) == (0, "")
    r = subprocess.run([*osaudit()], cwd=root, capture_output=True, text=True, check=False)
    assert (r.returncode, r.stdout) == (0, "")
    assert all(p.startswith(f"{SUB}/") for p in touched(repo, start))  # commits: the study only
    assert git(repo, "status", "--porcelain").split() == ["M", "README.md"]  # left as it was
    assert (root / "arms/r0-best/train.py").exists() and not (repo / "arms").exists()
    assert "refs/ar/studies/toy/attempts/" in (root / "REPORT.md").read_text()
    assert json.loads((root / "results/confirm-r0.json").read_text())["comparison"]["n"] >= 5
    assert git(repo, "worktree", "list").count("\n") == 1  # every attempt's worktree removed


def test_partial_worktree_holds_only_the_study(make_study: Make, tmp_path: Path) -> None:
    root = make_study(sub=SUB)
    repo = root.parent.parent
    head = git(repo, "rev-parse", "HEAD").strip()
    wt = tmp_path / "wt"
    _git.worktree(repo, wt, head, f"{SUB}/")
    assert (wt / SUB / "train.py").exists()
    assert not (wt / "other").exists() and not (wt / "README.md").exists()  # not copied
    assert git(wt, "status", "--porcelain") == ""  # absent, yet clean
    (wt / SUB / "train.py").write_text("changed\n")
    commit = _git.commit_attempt(wt / SUB, ["train.py"], "attempt")
    assert git(repo, "diff", "--name-only", head, commit).split() == [f"{SUB}/train.py"]
    assert git(repo, "show", f"{commit}:README.md") == "a repository with a study inside\n"


def test_gate_refuses_a_change_outside_the_study(make_study: Make) -> None:
    root = make_study(sub=SUB)
    repo = root.parent.parent
    cfg = load(root)
    assert cfg.prefix == f"{SUB}/" and cfg.attempts_ref == f"refs/ar/{SUB}/attempts"
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "other" / "data.txt").write_text("edited\n")
    (root / "train.py").write_text((root / "train.py").read_text() + "\n")
    git(repo, "commit", "-qam", "outside and inside")
    commit = git(repo, "rev-parse", "HEAD").strip()
    found = _gate.check(cfg, root, base, commit, [])
    assert found == [f"other/data.txt: outside the study's directory {SUB}/ (status M)"]


def test_workspace_holds_only_the_study(make_study: Make, tmp_path: Path) -> None:
    root = make_study(sub=SUB)
    space = tmp_path / "space"
    _workspace.make(root, space, load(root).holdout_glob)
    assert (space / "train.py").exists() and (space / "data/val.jsonl").exists()
    assert not (space / "data/holdout-0.jsonl").exists()
    assert not (space / "other").exists() and not (space / SUB).exists()


def test_walls_mask_the_repository(make_study: Make, tmp_path: Path) -> None:
    root = make_study(sub=SUB)
    repo = root.parent.parent
    assert _git.walls(root) == [repo / ".git", repo]
    git(repo, "worktree", "add", "-q", "-b", "study", str(tmp_path / "checkout"))
    other = tmp_path / "checkout" / SUB
    assert _git.walls(other) == [repo / ".git", repo, tmp_path / "checkout"]
    git(repo, "worktree", "remove", "--force", str(tmp_path / "checkout"))


@pytest.mark.parametrize("glob", ["../other/*", "/etc/passwd"])
def test_config_refuses_paths_outside_the_study(make_study: Make, glob: str) -> None:
    root = make_study(sub=SUB, **{'mutable = ["train.py"]': f'mutable = ["train.py", "{glob}"]'})
    with pytest.raises(ConfigError, match="not in the study"):
        load(root)


def test_ledger_is_the_studys(make_study: Make) -> None:
    root = make_study(sub=SUB)
    _study.init(root)
    assert (root / _ledger.PATH).exists() and not (root.parent.parent / "ar").exists()


def test_doctor_finds_a_command_reading_outside_the_study(make_study: Make) -> None:
    from autoresearch import _doctor
    root = make_study(sub=SUB, **{
        'command = ["python", "experiments/eval.py", "--seed", "{seed}", "{data}"]':
        'command = ["python", "experiments/eval.py", "--seed", "{seed}", "{data}", '
        '"../../other/data.txt"]'})
    found = [f for f in _doctor.check(root) if f.rule == "doctor/outside"]
    assert len(found) == 1 and "../../other/data.txt" in found[0].message


def test_agent_sandbox_masks_the_repository(make_study: Make, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent's sandbox is given the repository's walls to mask (bwrap's own handling of
    them is tested in test_agents; here they would be under /tmp, which it empties anyway)."""
    from autoresearch._agents import _claude_code
    root = make_study(sub=SUB, **{'backend = "scripted"': 'backend = "claude-code"'})
    repo = root.parent.parent
    seen: list[Path] = []
    monkeypatch.setattr(_claude_code, "bwrap_problem", lambda: None)

    def sandbox(wt: Path, hidden: list[Path], masked: list[Path], *rest: object) -> list[str]:
        seen.extend(masked)
        return ["bwrap"]

    monkeypatch.setattr(_claude_code, "sandbox", sandbox)
    _claude_code.ClaudeCode(load(root)).argv(tmp_path / "space", "hi")
    assert seen == [repo / ".git", repo]
