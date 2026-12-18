"""run.sandbox_share: a sandboxed run keeps the network and the session bus only when the study
says so, for a frozen wrapper that evaluates on a remote GPU; held-out data stays hidden."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest

from autoresearch import _doctor, _ledger, _run, _study
from autoresearch._config import ConfigError, load

from .conftest import Make, needs_bwrap
from .test_leaks import cheat

SHARE = {"[run]\n": '[run]\nsandbox_share = ["net", "dbus"]\n'}

# Scores 1 if it reaches a TCP server on the host's loopback, + 2 if it reaches the bus.
PROBE = r'''import json, os, socket, sys
net = bus = 0
try:
    socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2).close()
    net = 1
except OSError:
    pass
addr = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").removeprefix("unix:path=")
for path in {addr, os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"), "bus")}:
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect(path)
        s.close()
        bus = 2
    except OSError:
        pass
print(json.dumps({"score": net + bus}))
'''


def compare(root: Path, *flags: str) -> list[str]:
    instrument = root / _run.COMPARE
    instrument.parent.mkdir(parents=True, exist_ok=True)
    instrument.write_text(files("autoresearch").joinpath("templates", "ar_compare.py")
                          .read_text())
    return _run.compare_argv(load(root), "data/val.jsonl", 1)


def test_unset_keeps_the_network_not_the_bus(make_study: Make) -> None:
    argv = compare(make_study(**{"[run]\n": "[run]\nsandbox = true\n"}))
    i = argv.index("--isolate") + 1
    assert argv[i:i + 4] == ["--confine", "--share", "net", "--"]


@pytest.mark.parametrize(("share", "flags"), [
    ('["net", "dbus"]', ["--confine", "--share", "net", "--share", "dbus"]),
    ("[]", ["--confine"])])
def test_declared_walls_reach_the_instrument(make_study: Make, share: str,
                                             flags: list[str]) -> None:
    argv = compare(make_study(**{"[run]\n": f"[run]\nsandbox = true\nsandbox_share = {share}\n"}))
    i = argv.index("--isolate") + 1
    assert argv[i:i + len(flags)] == flags and argv[i + len(flags)] == "--"


def test_share_needs_the_sandbox(make_study: Make) -> None:
    root = make_study(**{"[run]\n": "[run]\nsandbox = false\nsandbox_share = []\n"})
    with pytest.raises(ConfigError, match="needs run.sandbox = true"):
        load(root)


@pytest.mark.parametrize("share", ["sandbox_share = []\n", ""])  # declared, or unset
def test_doctor_finds_an_instrument_that_cannot_confine(make_study: Make, share: str) -> None:
    root = make_study(**{"[run]\n": f"[run]\nsandbox = true\n{share}"})
    compare(root)
    path = root / _run.COMPARE
    path.write_text(path.read_text().replace("--confine", "--no-such-flag"))
    found = [f for f in _doctor.check(root) if f.rule == "doctor/instrument"]
    assert len(found) == 1 and "predates run.sandbox_share" in found[0].message


@pytest.fixture
def services() -> Iterator[tuple[int, Path]]:
    """A TCP server on the host's loopback and a session bus socket, outside /tmp (which the
    sandbox empties) in a directory it keeps (~/.cache)."""
    runtime = Path.home() / ".cache" / f"ar-{uuid.uuid4().hex[:8]}"
    runtime.mkdir(parents=True)
    bus = socket.socket(socket.AF_UNIX)
    bus.bind(str(runtime / "bus"))
    bus.listen(8)
    tcp = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                tcp.accept()[0].close()
            except OSError:
                return

    threading.Thread(target=serve, daemon=True).start()
    yield tcp.getsockname()[1], runtime
    tcp.close()
    bus.close()
    shutil.rmtree(runtime, ignore_errors=True)


@needs_bwrap
@pytest.mark.parametrize(("flags", "score"), [
    ([], 3),                                            # an instrument without --confine
    (["--confine"], 0),                                 # sandbox_share = []
    (["--confine", "--share", "net"], 1),
    (["--confine", "--share", "dbus"], 2),
    (["--confine", "--share", "net", "--share", "dbus"], 3)])
def test_instrument_cuts_what_is_not_shared(tmp_path: Path, services: tuple[int, Path],
                                            monkeypatch: pytest.MonkeyPatch, flags: list[str],
                                            score: int) -> None:
    port, runtime = services
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    (tmp_path / "probe.py").write_text(PROBE)
    (tmp_path / "data.txt").write_text("x\n")
    instrument = tmp_path / "ar_compare.py"
    instrument.write_text(files("autoresearch").joinpath("templates", "ar_compare.py")
                          .read_text())
    r = subprocess.run([sys.executable, str(instrument), "--data", "data.txt", "--seeds", "1",
                        "--metric", "score", "--direction", "max", "--isolate", *flags, "--",
                        "python3", "probe.py", str(port)],  # not under /tmp, which it empties
                       cwd=tmp_path, capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["arms"]["head"]["scores"] == [score]


@needs_bwrap
def test_shared_walls_still_hide_heldout_data(make_study: Make, tmp_path: Path) -> None:
    root = tmp_path / "toy"
    root = make_study([{"write": {"train.py": cheat(root)}}], **SHARE)
    _study.init(root)
    _study.loop(root, iterations=1)
    x = _ledger.read(root)[-1]
    assert x["decision"] == "discard", x  # the network and the bus show it no held-out file


# Scores 1 if it reaches the socket $AR_TEST_SOCK names, + 2 if /run holds the users' runtimes.
SESSION = r'''import json, os, socket
score = 0
try:
    socket.socket(socket.AF_UNIX).connect(os.environ["AR_TEST_SOCK"])
    score = 1
except OSError:
    pass
score += 2 * os.path.isdir("/run/user")
print(json.dumps({"score": score}))
'''


@needs_bwrap
def test_confine_cuts_the_session(tmp_path: Path, services: tuple[int, Path],
                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Confined, a run reaches neither /run nor a socket an environment variable names."""
    _, runtime = services
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(runtime / "agent.sock"))
    sock.listen(8)
    monkeypatch.setenv("AR_TEST_SOCK", str(runtime / "agent.sock"))
    (tmp_path / "probe.py").write_text(SESSION)
    (tmp_path / "data.txt").write_text("x\n")
    instrument = tmp_path / "ar_compare.py"
    instrument.write_text(files("autoresearch").joinpath("templates", "ar_compare.py")
                          .read_text())

    def score(*flags: str) -> int:
        r = subprocess.run([sys.executable, str(instrument), "--data", "data.txt", "--seeds",
                            "1", "--metric", "score", "--direction", "max", "--isolate", *flags,
                            "--", "python3", "probe.py"],
                           cwd=tmp_path, capture_output=True, text=True, check=False)
        assert r.returncode == 0, r.stderr
        return int(json.loads(r.stdout)["arms"]["head"]["scores"][0])

    try:
        assert score() & 1 and score("--confine", "--share", "net", "--share", "dbus") & 1 == 0
        assert score("--confine", "--share", "net") == 0
    finally:
        sock.close()
