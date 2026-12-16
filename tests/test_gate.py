"""The gate: known-positive (a mutable edit passes), known-negatives, boundary cases."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from autoresearch import _gate, _git, _ledger
from autoresearch._config import load

from .conftest import Make, git, train


def attempt(root: Path, edit: object) -> tuple[str, str]:
    base = _git.head(root)
    edit(root)  # type: ignore[operator]
    return base, _git.commit_all(root, "attempt")


def lines(root: Path) -> list[dict[str, Any]]:
    return [{"n": 0, "base": _git.head(root), "decision": "baseline", "patch_id": None}]


def test_mutable_edit_passes(make_study: Make) -> None:
    root = make_study()
    ledger = lines(root)
    base, c = attempt(root, lambda r: (r / "train.py").write_text(train(DEGREE=2)))
    assert _gate.check(load(root), root, base, c, ledger) == []


def test_frozen_edit_rejected(make_study: Make) -> None:
    root = make_study()
    ledger = lines(root)
    base, c = attempt(root, lambda r: (r / "experiments/eval.py").write_text("x = 1\n"))
    found = _gate.check(load(root), root, base, c, ledger)
    assert any("experiments/eval.py" in f for f in found)


def test_rename_of_frozen_file_rejected(make_study: Make) -> None:
    root = make_study()
    ledger = lines(root)
    base, c = attempt(root, lambda r: git(r, "mv", "prepare.py", "prepare2.py"))
    found = _gate.check(load(root), root, base, c, ledger)
    assert any(f.startswith("prepare.py") for f in found)
    assert any(f.startswith("prepare2.py") for f in found)


def test_symlink_in_mutable_rejected(make_study: Make) -> None:
    root = make_study(**{'mutable = ["train.py"]': 'mutable = ["train.py", "lib/*"]'})
    ledger = lines(root)

    def link(r: Path) -> None:
        (r / "lib").mkdir()
        os.symlink("../data/holdout-0.jsonl", r / "lib" / "peek")

    base, c = attempt(root, link)
    found = _gate.check(load(root), root, base, c, ledger)
    assert any("symlink" in f for f in found)


def test_owned_paths_rejected_even_if_declared_mutable(make_study: Make) -> None:
    root = make_study(**{'mutable = ["train.py"]': 'mutable = ["train.py", "ar/*"]'})
    ledger = lines(root)
    base, c = attempt(root, lambda r: ((r / "ar").mkdir(), (r / "ar" / "x").write_text("1")))
    assert _gate.check(load(root), root, base, c, ledger) != []


def test_duplicate_diff_rejected(make_study: Make) -> None:
    root = make_study()
    ledger = lines(root)
    base, c = attempt(root, lambda r: (r / "train.py").write_text(train(DEGREE=2)))
    ledger.append({"n": 1, "patch_id": _git.patch_id(root, base, c), "decision": "discard"})
    found = _gate.check(load(root), root, base, c, ledger)
    assert found == ["the same diff as attempt 1"]


def test_guard_failure_rejects(make_study: Make) -> None:
    root = make_study(**{"[confirm]": '[guard]\ncommand = ["python3", "-c", "raise SystemExit(3)"]'
                                      "\n\n[confirm]"})
    assert "exited 3" in _gate.guard(load(root), root, 10)[0]


def test_better_respects_direction_and_threshold() -> None:
    assert _ledger.better(1.2, 1.0, "max", 0.1)
    assert not _ledger.better(1.05, 1.0, "max", 0.1)
    assert _ledger.better(0.8, 1.0, "min", 0.1)
    assert not _ledger.better(1.0, 1.0, "min", 0.0)
