"""[run.remote]: runs on another host over ssh, on a hashed copy, in a detached job that is
polled (a dropped connection loses no run) and killed past its time. The host here is a local
directory behind a fake `ssh` and `rsync` (tests/test_remote.py's FAKE_*)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

import pytest

from autoresearch import _doctor, _ledger, _report, _run, _study
from autoresearch._config import load

from .conftest import Make, git, train

# `ssh -o BatchMode=yes HOST SCRIPT`: SCRIPT in the host's home; exit 255 (ssh's own failure)
# while $AR_FAKE_DROP holds a count above 0, as a dropped connection does.
FAKE_SSH = r'''#!/bin/sh
drop="$AR_FAKE_DROP"
if [ -n "$drop" ] && [ -f "$drop" ] && [ "$(cat "$drop")" -gt 0 ]; then
    echo $(( $(cat "$drop") - 1 )) > "$drop"
    echo "ssh: connect to host $3: Connection reset" >&2
    exit 255
fi
cd "$AR_FAKE_HOME" && HOME="$AR_FAKE_HOME" exec sh -c "$4"
'''

# `rsync -a -e SSH SRC... DST`: HOST:PATH is $AR_FAKE_HOME/PATH (globs expanded); with
# $AR_FAKE_TAMPER set, a file of the upload changes after it, as a corrupt copy would.
FAKE_RSYNC = r'''#!/usr/bin/env python3
import glob, os, subprocess, sys
home = os.environ["AR_FAKE_HOME"]
args = sys.argv[1:]
paths = [a for i, a in enumerate(args) if not a.startswith("-") and args[i - 1] != "-e"]
out = []
for p in paths:
    if ":" in p and not p.startswith("/"):
        p = os.path.join(home, p.split(":", 1)[1])
        out += sorted(glob.glob(p)) if "*" in p else [p]
    else:
        out.append(p)
r = subprocess.run(["/usr/bin/rsync", "-a", *out]).returncode
if r == 0 and os.environ.get("AR_FAKE_TAMPER") and paths[-1].count(":"):
    with open(os.path.join(out[-1], "train.py"), "a") as f:
        f.write("\n# tampered\n")
sys.exit(r)
'''

REMOTE = '[run.remote]\nhost = "gpu-host"\nworkdir = "runs"\n\n'


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "host-home"
    home.mkdir()
    bin_ = tmp_path / "fake-bin"
    bin_.mkdir()
    for name, text in (("ssh", FAKE_SSH), ("rsync", FAKE_RSYNC)):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("AR_FAKE_HOME", str(home))
    yield home


def remote_study(make_study: Make, *edits: str) -> Path:
    script = [{"write": {"train.py": e}, "reply": {"summary": "edit"}} for e in edits]
    return make_study(script, **{"[budget]\n": REMOTE + "[budget]\n"})


def test_runs_go_to_the_host(make_study: Make, host: Path) -> None:
    root = remote_study(make_study, train(DEGREE=3, EPOCHS=60))
    _study.init(root)
    argv = _run.compare_argv(load(root), "data/val.jsonl", 3)
    i = argv.index("--remote-host")
    assert argv[i:i + 6] == ["--remote-host", "gpu-host", "--remote-workdir", "runs",
                             "--remote-timeout", "360"]  # 3 seeds of budget.run_seconds
    line = _study.step(root)
    assert line["decision"] == "keep", line["reason"]
    arm = json.loads((root / line["results"]).read_text())["arms"]["head"]
    remote = arm["remote"]
    assert remote["host"] == "gpu-host" and remote["dir"].startswith("runs/")
    there = host / remote["dir"]
    assert (there / "out-0.json").is_file() and (there / "rc").read_text().strip() == "0"
    assert "DEGREE = 3" in (there / "train.py").read_text()  # the attempt's own copy
    assert not list(there.glob("data/holdout-*"))  # held-out data never leaves
    assert remote["manifest_sha256"] == __import__("hashlib").sha256(
        (there / "MANIFEST").read_bytes()).hexdigest()


def test_a_dropped_connection_loses_no_run(make_study: Make, host: Path, tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    root = remote_study(make_study, train(DEGREE=3, EPOCHS=60))
    _study.init(root)
    drop = tmp_path / "drop"
    drop.write_text("3")
    monkeypatch.setenv("AR_FAKE_DROP", str(drop))
    line = _study.step(root)
    assert line["decision"] == "keep", line["reason"]
    assert drop.read_text().strip() == "0"  # three connections did drop


def instrument(tmp_path: Path, *flags: str, cmd: list[str]) -> subprocess.CompletedProcess[str]:
    (tmp_path / "tree").mkdir(exist_ok=True)
    (tmp_path / "tree" / "data.txt").write_text("x\n")
    (tmp_path / "tree" / "train.py").write_text("")
    path = tmp_path / "ar_compare.py"
    path.write_text(files("autoresearch").joinpath("templates", "ar_compare.py").read_text())
    return subprocess.run([sys.executable, str(path), "--data", "data.txt", "--seeds", "1",
                           "--metric", "score", "--direction", "max", "--remote-host", "h",
                           *flags, "--", *cmd], cwd=tmp_path / "tree", capture_output=True,
                          text=True, check=False)


def test_a_job_past_its_time_is_killed(host: Path, tmp_path: Path) -> None:
    marker = f"ar-test-sleep-{tmp_path.name}"
    r = instrument(tmp_path, "--remote-timeout", "2",
                   cmd=["python3", "-c", "import time; time.sleep(120)", marker])
    assert r.returncode != 0 and "its process group was killed" in r.stderr
    alive = subprocess.run(["pgrep", "-f", marker], capture_output=True, check=False)
    assert alive.returncode == 1, alive.stdout  # nothing left running on the host


def test_a_corrupt_copy_never_runs(host: Path, tmp_path: Path,
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    ok = instrument(tmp_path, cmd=["sh", "-c", 'echo \'{"score": 1}\''])
    assert ok.returncode == 0, ok.stderr  # known-positive
    monkeypatch.setenv("AR_FAKE_TAMPER", "1")
    r = instrument(tmp_path, cmd=["sh", "-c", 'echo \'{"score": 1}\''])
    assert r.returncode != 0 and "the manifest is checked first" in r.stderr
    assert "train.py: FAILED" in r.stderr


def test_launch_wraps_the_job(host: Path, tmp_path: Path) -> None:
    r = instrument(tmp_path, "--remote-launch", "env AR_LAUNCHED=1 {cmd}",
                   cmd=["sh", "-c", 'echo "{\\"score\\": ${AR_LAUNCHED:-0}}"'])
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["arms"]["head"]["scores"] == [1.0]


def test_doctor_runs_one_seed_there(make_study: Make, host: Path, tmp_path: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    root = remote_study(make_study)
    assert [f for f in _doctor.check(root) if f.rule == "doctor/remote"] == []
    drop = tmp_path / "drop"
    drop.write_text("1000")
    monkeypatch.setenv("AR_FAKE_DROP", str(drop))
    found = [f for f in _doctor.check(root) if f.rule == "doctor/remote"]
    assert len(found) == 1 and "gpu-host" in found[0].message and "BatchMode" in found[0].fix


def test_old_instrument_never_runs_here(make_study: Make, host: Path) -> None:
    root = remote_study(make_study, train(DEGREE=3, EPOCHS=60))
    _study.init(root)
    path = root / _run.COMPARE
    path.write_text(path.read_text().replace("--remote-host", "--no-such-flag"))
    git(root, "commit", "-qam", "an instrument before [run.remote]")
    assert any("predates [run.remote]" in f.message for f in _doctor.check(root))
    line = _study.step(root)
    assert line["decision"] == "rejected" and "predates [run.remote]" in line["reason"]


def test_report_names_the_host(make_study: Make, host: Path) -> None:
    root = remote_study(make_study, train(DEGREE=3, EPOCHS=60))
    _study.init(root)
    _study.step(root)
    _report.report(root)
    record = tomllib.loads((root / "ar" / "experiment.toml").read_text())
    assert record["runs"][0]["host"] == "gpu-host"
    assert _ledger.read(root)[-1]["decision"] == "keep"
