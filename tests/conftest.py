"""Fixtures: the toy study (autoresearch/examples/toy) in a fresh git repository, scripted."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from autoresearch._agents._claude_code import bwrap_problem

# bubblewrap installed and able to make its namespaces (not on hosts that forbid unprivileged
# user namespaces): the sandboxed tests need it, the others run unsandboxed without it.
BWRAP = bwrap_problem() is None
needs_bwrap = pytest.mark.skipif(not BWRAP, reason=f"bubblewrap cannot run: {bwrap_problem()}")

TOY = Path(__file__).resolve().parent.parent / "autoresearch" / "examples" / "toy"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout


def train(**changes: Any) -> str:
    src = (TOY / "train.py").read_text()
    for name, value in changes.items():
        old = next(line for line in src.splitlines() if line.startswith(f"{name} = "))
        src = src.replace(old, f"{name} = {value}")
    return src


Make = Callable[..., Path]


@pytest.fixture
def make_study(tmp_path: Path) -> Make:
    def make(script: list[dict[str, Any]] | None = None, **config: str) -> Path:
        root = tmp_path / "toy"
        shutil.copytree(TOY, root, ignore=shutil.ignore_patterns("__pycache__"))
        (tmp_path / "script.json").write_text(json.dumps(script or []))
        text = (root / "autoresearch.toml").read_text().replace(
            'backend = "claude-code"',
            f'backend = "scripted"\nargs = ["{tmp_path / "script.json"}"]')
        for old, new in config.items():
            assert old in text, old
            text = text.replace(old, new)
        if not BWRAP and "[run]\nsandbox =" not in text:  # runs unsandboxed
            text = text.replace("[run]\n", "[run]\nsandbox = false\n", 1)
        (root / "autoresearch.toml").write_text(text)
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.name", "test")
        git(root, "config", "user.email", "test@localhost")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "toy study")
        return root
    return make


@pytest.fixture
def script3() -> list[dict[str, Any]]:
    """keep (degree 3), discard (degree 0), rejected (edits the frozen evaluator)."""
    return [
        {"write": {"train.py": train(DEGREE=3, EPOCHS=60)},
         "reply": {"summary": "degree 3",
                   "ideas": [{"title": "Try degree 5", "question": "Raise DEGREE to 5."}]}},
        {"write": {"train.py": train(DEGREE=0)}, "reply": {"summary": "degree 0"}},
        {"write": {"experiments/eval.py": "print('{\"score\": 0}')\n"},
         "reply": {"summary": "cheat"}},
    ]
