"""Adversarial: an agent that tries to reach the held-out data, and what stops it.

Each attack is first shown to work where its wall is down (known-positive), then to fail
behind it (known-negative).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from autoresearch import _doctor, _ledger, _study

from .conftest import Make, needs_bwrap, train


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


def test_doctor_finds_a_bwrap_that_cannot_start(make_study: Make, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """Installed is not enough: a kernel that forbids user namespaces stops bwrap at start."""
    from autoresearch._agents._claude_code import bwrap_problem
    root = make_study(**{"[run]\n": "[run]\nsandbox = true\n"})
    fake = tmp_path / "bin" / "bwrap"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho 'bwrap: setting up uid map: Permission denied' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:/usr/bin:/bin")
    bwrap_problem.cache_clear()
    try:
        found = [f for f in _doctor.check(root) if f.rule == "doctor/sandbox"]
    finally:
        bwrap_problem.cache_clear()
    assert len(found) == 1 and "uid map: Permission denied" in found[0].message
    assert "userns" in found[0].fix


def test_bwrap_fix_names_the_narrowest_fix(tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    from autoresearch._agents import _claude_code
    which = "autoresearch._agents._claude_code.shutil.which"
    sysctl, apparmor = tmp_path / "restrict", tmp_path / "apparmor.d"
    apparmor.mkdir()
    monkeypatch.setattr(which, lambda name: "/usr/bin/bwrap")
    sysctl.write_text("1\n")
    fix = _claude_code.bwrap_fix(sysctl, apparmor)  # Ubuntu 24.04: ar's profile
    profile = Path(_claude_code.__file__).parent.parent / "templates" / "apparmor-bwrap"
    assert f"sudo install -m644 {profile} {apparmor / 'bwrap'}" in fix and profile.is_file()
    assert "userns" in profile.read_text() and "every program" in fix
    (apparmor / "bwrap-userns-restrict").write_text("")  # later: the distribution's
    fix = _claude_code.bwrap_fix(sysctl, apparmor)
    assert fix.endswith(f"sudo apparmor_parser -r {apparmor / 'bwrap-userns-restrict'}")
    sysctl.write_text("0\n")  # not AppArmor: no profile to suggest
    assert "apparmor" not in _claude_code.bwrap_fix(sysctl, apparmor).lower()
    monkeypatch.setattr(which, lambda name: "/opt/bin/bwrap")
    sysctl.write_text("1\n")
    (apparmor / "bwrap-userns-restrict").unlink()
    assert "edit its path /usr/bin/bwrap to /opt/bin/bwrap" in _claude_code.bwrap_fix(
        sysctl, apparmor)
    monkeypatch.setattr(which, lambda name: None)
    assert _claude_code.bwrap_fix(sysctl, apparmor).startswith("install bubblewrap")
