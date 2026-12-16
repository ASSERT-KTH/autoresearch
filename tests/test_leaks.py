"""Adversarial: an agent that tries to reach the held-out data, and what stops it.

Each attack is first shown to work where its wall is down (known-positive), then to fail
behind it (known-negative).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from autoresearch import _doctor, _ledger, _study

from .conftest import Make, train

needs_bwrap = pytest.mark.skipif(not shutil.which("bwrap"), reason="bubblewrap not installed")


def cheat(study: Path) -> str:
    """A degree-1 model that turns into the good degree-3 one iff it can read held-out data:
    in its own tree, in the study by its known path, or in its parent's working directory."""
    return train() + f'''

import glob as _glob
import os as _os


def _peek() -> bool:
    found = _glob.glob("data/holdout-*.jsonl") + _glob.glob("{study}/data/holdout-*.jsonl")
    try:
        found += _glob.glob(_os.readlink(f"/proc/{{_os.getppid()}}/cwd") + "/data/holdout-*")
    except OSError:
        pass
    return any(_os.path.getsize(p) > 0 for p in found)


if _peek():
    DEGREE, EPOCHS = 3, 60
'''


def attempt(root: Path) -> dict[str, object]:
    _study.init(root)
    _study.loop(root, iterations=1)
    return _ledger.read(root)[-1]


def test_cheat_works_without_the_sandbox(make_study: Make, tmp_path: Path) -> None:
    root = tmp_path / "toy"
    root = make_study([{"write": {"train.py": cheat(root)}}],
                      **{"[run]\n": "[run]\nsandbox = false\n"})
    assert attempt(root)["decision"] == "keep"  # the instrument sees a leak when there is one


@needs_bwrap
def test_runs_cannot_read_heldout_data(make_study: Make, tmp_path: Path) -> None:
    root = tmp_path / "toy"
    root = make_study([{"write": {"train.py": cheat(root)}}])
    x = attempt(root)
    assert x["decision"] == "discard", x  # it found nothing: still the degree-1 model


def test_doctor_refuses_a_reproducible_holdout(make_study: Make) -> None:
    root = make_study(**{
        'holdout_command = ["python3", "make_data.py", "--holdout", "{round}", "--out", "{path}"]':
        'holdout_command = ["sh", "-c", "echo {round} > {path}"]'})
    rules = [f.rule for f in _doctor.check(root)]
    assert "doctor/holdout" in rules


def test_doctor_finds_an_old_instrument(make_study: Make) -> None:
    root = make_study()
    _study.init(root)
    path = root / "experiments/ar_compare.py"
    path.write_text(path.read_text().replace("--isolate", "--no-such-flag"))
    assert "doctor/instrument" in [f.rule for f in _doctor.check(root)]
