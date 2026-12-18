"""The `command` backend: any agent CLI by its argv, prompt on stdin, reply on stdout."""

from __future__ import annotations

import json
import shutil
import socket
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from autoresearch import _doctor, _ledger, _study
from autoresearch._agents import backend
from autoresearch._agents._command import Command
from autoresearch._config import load

from .conftest import Make, git, needs_bwrap

# A fake agent CLI: reads its prompt on stdin, records what it sees, edits train.py, and
# prints prose, then its reply (the last JSON object). Its arguments choose a failure.
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time, pathlib
prompt = sys.stdin.read()
args = sys.argv[1:]
if "--sleep" in args:
    time.sleep(30)
if "--fail" in args:
    print("no API key in the keyring\n\x1b[0m", file=sys.stderr)  # a trace ends with a reset
    sys.exit(3)
log = pathlib.Path(os.environ["FAKE_LOG"])
bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
h = pathlib.Path("data/holdout-0.jsonl")
log.write_text(json.dumps({
    "args": args, "prompt": prompt, "cwd": os.getcwd(), "bus": bus,
    "bus_there": os.path.exists(bus.removeprefix("unix:path=")) if bus else False,
    "holdout": h.read_text() if h.exists() else None}))
src = pathlib.Path("train.py").read_text().replace("DEGREE = 1", "DEGREE = 3")
pathlib.Path("train.py").write_text(src)
reply = {"summary": "degree 3", "ideas": [{"title": "Degree 4", "question": "Try 4."}]}
print("I raised the degree.\n" + json.dumps({"draft": 1}) + "\nFinal:\n" + json.dumps(reply))
'''


@pytest.fixture
def where(tmp_path: Path) -> Iterator[Path]:
    """Outside /tmp (which the sandbox empties), in a directory it may write (~/.cache)."""
    d = Path.home() / ".cache" / "autoresearch-tests" / f"command-{tmp_path.name}"
    d.mkdir(parents=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def study(make_study: Make, where: Path, monkeypatch: pytest.MonkeyPatch, *args: str,
          sandbox: bool = False, timeout: int = 900) -> Path:
    exe = where / "bin" / "agent.py"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    argv = json.dumps([str(exe), "--tier", "hard", *args])
    monkeypatch.setenv("FAKE_LOG", str(where / "probe.json"))
    monkeypatch.setenv("XDG_STATE_HOME", str(where / "state"))
    return _make(make_study, argv, sandbox, timeout)


def _make(make_study: Make, argv: str, sandbox: bool, timeout: int) -> Path:
    root = make_study(**{"timeout_seconds = 900": f"timeout_seconds = {timeout}\n"
                                                  f"sandbox = {str(sandbox).lower()}"})
    text = (root / "autoresearch.toml").read_text()
    start = text.index('backend = "scripted"')
    end = text.index("\n", text.index("args = [", start))
    text = text[:start] + f'backend = "command"\nargs = {argv}' + text[end:]
    (root / "autoresearch.toml").write_text(text)
    git(root, "commit", "-qam", "command backend")
    return root


def test_command_attempt(make_study: Make, where: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = study(make_study, where, monkeypatch)
    be = backend(load(root))
    assert isinstance(be, Command) and be.name == "command"
    _study.init(root)
    line = _study.step(root)
    assert line["decision"] == "keep" and line["backend"] == "command", line["reason"]
    seen = json.loads((where / "probe.json").read_text())
    assert seen["args"] == ["--tier", "hard"]
    assert seen["prompt"].startswith("Automated research loop, attempt 1.")  # on stdin
    assert Path(seen["cwd"]).name == "agent" and seen["holdout"] is None
    transcript = Path(line["transcript"])
    assert transcript.suffix == ".txt" and "I raised the degree." in transcript.read_text()
    assert (root / "ideas" / "degree-4.toml").exists()  # the last JSON object, not the draft


def test_command_failure(make_study: Make, where: Path,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    root = study(make_study, where, monkeypatch, "--fail")
    _study.init(root)
    line = _study.step(root)
    assert line["decision"] == "rejected"
    assert line["reason"] == "agent failed: agent.py exited 3: no API key in the keyring"
    assert [f.rule for f in _doctor.check(root)] == ["doctor/agent-turn"]


def test_command_timeout(make_study: Make, where: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = study(make_study, where, monkeypatch, "--sleep", timeout=1)
    _study.init(root)
    line = _study.step(root)
    assert line["reason"] == "agent failed: agent over 1 s"


def test_command_needs_args(make_study: Make) -> None:
    root = make_study(**{'backend = "scripted"': 'backend = "command"'})
    text = (root / "autoresearch.toml").read_text()
    start = text.index("args = [")
    (root / "autoresearch.toml").write_text(text[:start] + "args = []" +
                                            text[text.index("\n", start):])
    with pytest.raises(ValueError, match="needs agent.args"):
        backend(load(root))


def test_doctor_on_command_backend(make_study: Make, where: Path,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    root = study(make_study, where, monkeypatch)
    assert _doctor.check(root) == []  # known-positive: found, starts, makes its turn
    (where / "bin" / "agent.py").unlink()
    found = _doctor.check(root)
    assert [f.rule for f in found] == ["doctor/agent"] and "not found" in found[0].message


@needs_bwrap
def test_command_sandbox_binds_the_session_bus(make_study: Make, where: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = where / "run"
    runtime.mkdir()
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(runtime / "bus"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    try:
        root = study(make_study, where, monkeypatch, sandbox=True)
        _study.init(root)
        line = _study.step(root)
    finally:
        sock.close()
    assert line["decision"] == "keep", line["reason"]
    seen = json.loads((where / "probe.json").read_text())
    assert seen["bus"] == f"unix:path={runtime / 'bus'}" and seen["bus_there"]
    assert seen["holdout"] is None
    assert _ledger.read(root)[-1]["backend"] == "command"
