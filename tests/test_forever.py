"""Rounds without end: `ar forever`, `ar next`, publishing; `ar doctor`, `ar service`, `ar new`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from autoresearch import _doctor, _ledger, _service, _study
from autoresearch._forever import forever
from autoresearch._run import osaudit

from .conftest import BWRAP, Make, git, train

TWO_ROUNDS = [  # attempt n is item n-1; round 1 starts with a baseline at n = 3 (plateau = 1)
    {"write": {"train.py": train(DEGREE=3, EPOCHS=5)}},
    {"write": {"train.py": train(DEGREE=0)}},
    {"write": {"train.py": train(DEGREE=3, EPOCHS=5, LR=0.0)}},
    {"write": {"train.py": train(DEGREE=3, EPOCHS=60)}},
    {"write": {"train.py": train(DEGREE=1, EPOCHS=1)}},  # a discard: the question stays open
]


def test_forever_two_rounds_publish_and_stay_audited(make_study: Make, tmp_path: Path) -> None:
    root = make_study(TWO_ROUNDS, **{"plateau = 8": "plateau = 1"})
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git(root, "remote", "add", "origin", str(remote))
    said: list[str] = []
    verdicts = forever(root, rounds=2, say=said.append)
    assert [v.round for v in verdicts] == [0, 1]
    assert verdicts[0].decision == "GO"
    for k in (0, 1):
        assert (root / f"results/confirm-r{k}.json").exists()
        assert (root / f"data/holdout-{k}.jsonl").exists()
    assert (root / "data/holdout-2.jsonl").exists()  # round 2 is ready
    rounds = [_ledger.round_of(x) for x in _ledger.read(root) if x["decision"] == "baseline"]
    assert rounds == [0, 1, 2]
    r = subprocess.run([*osaudit()], cwd=root, capture_output=True, text=True, check=False)
    assert (r.returncode, r.stdout) == (0, "")  # round 0's claim is still fresh after round 1
    assert "## Round r1 (confirmatory)" in (root / "REPORT.md").read_text()
    published = git(remote, "rev-parse", "main").strip()  # pushed after round 1's report
    assert git(root, "log", "-1", "--format=%s", published).strip() == "ar: report"
    assert git(remote, "for-each-ref", "refs/ar/attempts").strip() != ""
    log = (root / _study.log_path(root)).read_text()
    assert "data/holdout-2.jsonl" in log


def test_forever_attempt_budget(make_study: Make) -> None:
    root = make_study([], **{"plateau = 8": "plateau = 2"})
    said: list[str] = []
    assert forever(root, attempts=3, say=said.append) == []
    assert len(said) == 3


def test_next_needs_a_confirmed_round(make_study: Make) -> None:
    root = make_study([])
    _study.init(root)
    with pytest.raises(_study.StudyError, match="not confirmed"):
        _study.next_round(root)


def test_single_round_study_stops(make_study: Make, script3: list[dict[str, object]]) -> None:
    root = make_study(script3[:1], **{
        'confirm = "data/holdout-{round}.jsonl"': 'confirm = "data/holdout-0.jsonl"',
        "plateau = 8": "plateau = 1"})
    said: list[str] = []
    verdicts = forever(root, say=said.append)
    assert len(verdicts) == 1 and "stopping" in said[-1]


def test_doctor_silent_on_ready_toy(make_study: Make) -> None:  # known-positive
    root = make_study(**{'backend = "scripted"': 'backend = "claude-code"\nbinary = "/bin/true"\n'
                                                 "sandbox = false"})
    assert _doctor.check(root) == []


def test_doctor_findings(make_study: Make, tmp_path: Path) -> None:  # known-negatives
    assert [f.rule for f in _doctor.check(tmp_path)] == ["doctor/git"]
    root = make_study(**{
        'command = ["python", "experiments/eval.py", "--seed", "{seed}", "{data}"]':
        'command = ["python3", "-c", "print({seed})", "{data}"]',
        'confirm = "data/holdout-{round}.jsonl"': 'confirm = "data/holdout-0.jsonl"'})
    (root / "stray.txt").write_text("x")
    rules = {f.rule for f in _doctor.check(root)}
    assert {"doctor/dirty", "doctor/run", "doctor/one-round"} <= rules
    (root / "autoresearch.toml").write_text("schema = 'nope'\n")
    assert [f.rule for f in _doctor.check(root)] == ["doctor/config"]


def test_service_unit(tmp_path: Path) -> None:
    text = _service.unit(tmp_path)
    assert f"--root {tmp_path.resolve()} forever" in text
    assert "Restart=on-failure" in text and "RestartPreventExitStatus=1 2" in text
    assert _service.name(tmp_path).startswith(f"autoresearch-{tmp_path.name}-")


def test_new_toy_is_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from autoresearch._cli import main
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@t"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@t")):
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as e:
        main(["new", "toy", str(tmp_path / "study")])
    assert e.value.code == 0
    root = tmp_path / "study"
    text = (root / "autoresearch.toml").read_text().replace(
        'backend = "claude-code"', 'backend = "claude-code"\nbinary = "/bin/true"\nsandbox = false')
    if not BWRAP:
        text = text.replace("[run]\n", "[run]\nsandbox = false\n", 1)
    (root / "autoresearch.toml").write_text(text)
    git(root, "commit", "-qam", "test binary")
    assert [f.line() for f in _doctor.check(root)] == []
    assert json.loads((root / "data/val.jsonl").read_text().splitlines()[0])["x"]


def test_forever_stops_on_a_broken_agent(make_study: Make) -> None:
    root = make_study(**{'backend = "scripted"': 'backend = "claude-code"\nbinary = "/bin/false"\n'
                                                 "sandbox = false"})
    said: list[str] = []
    with pytest.raises(_study.StudyError, match="failed 3 attempts in a row"):
        forever(root, say=said.append)
    assert len(said) == 3 and all("agent failed: claude exited 1" in s for s in said)


def test_doctor_probes_the_agent(make_study: Make) -> None:
    root = make_study(**{'backend = "scripted"': 'backend = "claude-code"\nbinary = "/bin/false"\n'
                                                 "sandbox = false"})
    found = _doctor.check(root)
    assert [f.rule for f in found] == ["doctor/agent"] and "exited 1" in found[0].message


def test_agent_env_drops_own_venv(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from autoresearch._agents._claude_code import agent_env
    own = str(Path(sys.executable).parent)
    monkeypatch.setenv("PATH", f"{own}:/usr/bin")
    monkeypatch.setenv("VIRTUAL_ENV", "/x")
    env = agent_env()
    assert env["PATH"] == "/usr/bin" and "VIRTUAL_ENV" not in env


def test_doctor_runs_one_agent_turn(make_study: Make, tmp_path: Path) -> None:
    exe = tmp_path / "half-claude"  # starts, but cannot work: what only a real turn shows
    exe.write_text('#!/bin/sh\n[ "$1" = --version ] && exit 0\necho "cannot write" >&2\nexit 7\n')
    exe.chmod(0o755)
    root = make_study(**{'backend = "scripted"': f'backend = "claude-code"\nbinary = "{exe}"\n'
                                                 "sandbox = false"})
    found = _doctor.check(root)
    assert [f.rule for f in found] == ["doctor/agent-turn"]
    assert "exited 7: cannot write" in found[0].message


def test_forever_stops_when_the_question_is_exhausted(make_study: Make) -> None:
    root = make_study([{"write": {"train.py": train(DEGREE=3, EPOCHS=60)}}, {}, {}],
                      **{"plateau = 8": "plateau = 2"})
    said: list[str] = []
    verdicts = forever(root, say=said.append)
    assert [v.decision for v in verdicts] == ["GO"]  # what the round kept is confirmed first
    assert said[-1] == "question exhausted: the agent changed nothing in 2 attempts in a row"
    assert not (root / "data/holdout-1.jsonl").exists()  # no round started for nothing


def test_forever_exhausted_without_keep(make_study: Make) -> None:
    root = make_study([], **{"plateau = 8": "plateau = 2"})
    said: list[str] = []
    assert forever(root, say=said.append) == []
    assert said[-1].startswith("question exhausted")
