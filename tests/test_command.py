"""The `command` backend: any agent CLI by its argv, prompt on stdin, reply on stdout."""

from __future__ import annotations

import json
import shutil
import socket
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import keyring
import pytest

from autoresearch import _doctor, _ledger, _study
from autoresearch._agents import _claude_code, backend
from autoresearch._agents._command import Command
from autoresearch._config import load

from .conftest import Make, git, needs_bwrap

# A fake agent CLI: reads its prompt on stdin, records what it sees, edits train.py, and
# prints prose, then its reply (the last JSON object). Its arguments choose a failure.
FAKE = r'''#!/usr/bin/env python3
import json, os, socket, subprocess, sys, time, pathlib
prompt = sys.stdin.read()
args = sys.argv[1:]
if "--sleep" in args:
    time.sleep(30)
if "--fail" in args:
    print("no API key in the keyring\n\x1b[0m", file=sys.stderr)  # a trace ends with a reset
    sys.exit(3)
log = pathlib.Path(os.environ["FAKE_LOG"])
h = pathlib.Path("data/holdout-0.jsonl")
seen = {"args": args, "prompt": prompt, "cwd": os.getcwd(),
        "holdout": h.read_text() if h.exists() else None,
        "run": sorted(os.listdir("/run")) if os.path.isdir("/run") else []}
if sock := os.environ.get("AR_TEST_SOCK"):
    try:
        socket.socket(socket.AF_UNIX).connect(sock)
        seen["sock"] = "connected"
    except OSError:
        seen["sock"] = "refused"
if "--keys" in args:  # never outside the sandbox: it would write to the user's keyring
    import keyring
    seen["key"] = keyring.get_password("ar-test", "api_key")
    seen["other"] = keyring.get_password("ar-test", "other")
    try:
        keyring.set_password("ar-test", "api_key", "x")
        seen["set"] = True
    except Exception:
        seen["set"] = False
    seen["cli"] = subprocess.run([sys.executable, "-m", "keyring", "get", "ar-test", "api_key"],
                                 capture_output=True, text=True).stdout.strip()
log.write_text(json.dumps(seen))
src = pathlib.Path("train.py").read_text().replace("DEGREE = 1", "DEGREE = 3")
pathlib.Path("train.py").write_text(src)
reply = {"summary": "degree 3", "ideas": [{"title": "Degree 4", "question": "Try 4."}]}
print("I raised the degree.\n" + json.dumps({"draft": 1}) + "\nFinal:\n" + json.dumps(reply))
'''


def _python() -> str | None:
    """An interpreter with keyring the sandbox can see (outside /tmp, which it empties)."""
    for exe in (sys.executable, shutil.which("python3")):
        if exe and not Path(exe).is_relative_to("/tmp") and subprocess.run(
                [exe, "-c", "import keyring"], capture_output=True, check=False).returncode == 0:
            return exe
    return None


PYTHON = _python()


@pytest.fixture
def where(tmp_path: Path) -> Iterator[Path]:
    """Outside /tmp (which the sandbox empties), in a directory it may write (~/.cache)."""
    d = Path.home() / ".cache" / "autoresearch-tests" / f"command-{tmp_path.name}"
    d.mkdir(parents=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def study(make_study: Make, where: Path, monkeypatch: pytest.MonkeyPatch, *args: str,
          sandbox: bool = False, timeout: int = 900, secrets: str = "") -> Path:
    exe = where / "bin" / "agent.py"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text(FAKE.replace("/usr/bin/env python3", PYTHON or "/usr/bin/env python3", 1))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    argv = json.dumps([str(exe), "--tier", "hard", *args])
    monkeypatch.setenv("FAKE_LOG", str(where / "probe.json"))
    monkeypatch.setenv("XDG_STATE_HOME", str(where / "state"))
    return _make(make_study, argv, sandbox, timeout, secrets)


def _make(make_study: Make, argv: str, sandbox: bool, timeout: int, secrets: str = "") -> Path:
    root = make_study(**{"timeout_seconds = 900": f"timeout_seconds = {timeout}\n"
                                                  f"sandbox = {str(sandbox).lower()}"})
    text = (root / "autoresearch.toml").read_text()
    start = text.index('backend = "scripted"')
    end = text.index("\n", text.index("args = [", start))
    extra = f"\nsecrets = {secrets}" if secrets else ""
    text = text[:start] + f'backend = "command"\nargs = {argv}{extra}' + text[end:]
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
@pytest.mark.skipif(PYTHON is None, reason="no python3 with keyring outside /tmp")
def test_command_sandbox_hides_the_session(make_study: Make, where: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """No /run (session bus: systemd starts processes outside the sandbox), no socket an
    environment variable names; the keys of agent.secrets, and only those, read-only."""
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(where / "agent.sock"))
    sock.listen()
    monkeypatch.setenv("AR_TEST_SOCK", str(where / "agent.sock"))
    socket.socket(socket.AF_UNIX).connect(str(where / "agent.sock"))  # known-positive: outside
    vault = {("ar-test", "api_key"): "s3cret-value", ("ar-test", "other"): "not-handed-over"}
    monkeypatch.setattr(keyring, "get_password", lambda s, n: vault.get((s, n)))
    argvs: list[list[str]] = []
    real = Command.argv

    def spy(self: Command, *a: Any) -> list[str]:
        argvs.append(real(self, *a))
        return argvs[-1]
    monkeypatch.setattr(Command, "argv", spy)
    try:
        root = study(make_study, where, monkeypatch, "--keys", sandbox=True,
                     secrets='[["ar-test", "api_key"]]')
        _study.init(root)
        line = _study.step(root)
    finally:
        sock.close()
    assert line["decision"] == "keep", line["reason"]
    seen = json.loads((where / "probe.json").read_text())
    assert seen["key"] == seen["cli"] == "s3cret-value"
    assert seen["other"] is None and seen["set"] is False
    assert "user" not in seen["run"] and "dbus" not in seen["run"]
    assert seen["sock"] == "refused" and seen["holdout"] is None
    assert argvs and not any("s3cret" in " ".join(a) for a in argvs)
    assert _ledger.read(root)[-1]["backend"] == "command"


@needs_bwrap
def test_command_missing_key(make_study: Make, where: Path,
                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keyring, "get_password", lambda s, n: None)
    root = study(make_study, where, monkeypatch, sandbox=True, secrets='[["ar-test", "gone"]]')
    _study.init(root)
    line = _study.step(root)
    assert line["reason"] == "agent failed: agent.secrets: no key ar-test/gone in the keyring"
    assert [f.rule for f in _doctor.check(root)] == ["doctor/agent-turn"]


def test_private_hides_the_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without bubblewrap: the arguments hiding /run, ~/.ssh, and the sockets the
    environment names (but not a regular file, nor a relative path)."""
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(tmp_path / "s.sock"))
    try:
        (tmp_path / "plain").write_text("")
        monkeypatch.setenv("AR_A", f"unix:path={tmp_path / 's.sock'},guid=1")
        monkeypatch.setenv("AR_B", str(tmp_path / "plain"))
        monkeypatch.setenv("AR_C", "s.sock")
        monkeypatch.chdir(tmp_path)
        argv = _claude_code.private(home)
    finally:
        sock.close()
    assert argv[:2] == ["--tmpfs", "/run"]
    assert ["--tmpfs", str(home / ".ssh")] == argv[argv.index(str(home / ".ssh")) - 1:][:2]
    if not tmp_path.is_relative_to("/tmp"):  # what lies in /tmp is gone anyway
        assert argv.count("/dev/null") == 1 and str((tmp_path / "s.sock").resolve()) in argv
    assert str(tmp_path / "plain") not in argv
