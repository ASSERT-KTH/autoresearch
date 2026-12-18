"""End to end on the toy study: init, loop, confirm, report, and osaudit silent at the end."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from autoresearch import _ledger, _study
from autoresearch._config import ConfigError
from autoresearch._report import report
from autoresearch._run import osaudit

from .conftest import Make, git


def audit(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([*osaudit(), *args], cwd=root, capture_output=True, text=True,
                          check=False)


def test_init_is_audited_clean_and_idempotent(make_study: Make) -> None:
    root = make_study()
    line = _study.init(root)
    assert line is not None and line["decision"] == "baseline"
    assert line["noise_sd"] > 0 and line["threshold"] >= line["noise_sd"]
    r = audit(root)
    assert (r.returncode, r.stdout) == (0, "")
    head = git(root, "rev-parse", "HEAD")
    assert _study.init(root) is None
    assert git(root, "rev-parse", "HEAD") == head


def test_init_refuses_uncommitted_data(make_study: Make) -> None:
    root = make_study()
    (root / "data" / "val.jsonl").write_text("{}\n")
    with pytest.raises(_study.StudyError, match="not clean"):
        _study.init(root)


def test_loop_records_every_attempt(make_study: Make, script3: list[dict[str, Any]]) -> None:
    root = make_study(script3)
    _study.init(root)
    lines = _study.loop(root, iterations=4)
    assert [x["decision"] for x in lines] == ["keep", "discard", "rejected", "rejected"]
    assert lines[3]["reason"] == "no change"
    ledger = _ledger.read(root)
    assert len(ledger) == 5
    assert git(root, "rev-parse", "refs/ar/attempts/1").strip() == lines[0]["commit"]
    assert "DEGREE = 3" in (root / "train.py").read_text()
    assert git(root, "status", "--porcelain") == ""
    idea = (root / "ideas" / "try-degree-5.toml").read_text()
    assert 'status = "started"' in idea and "attempt 2" in idea


def test_loop_is_deterministic(make_study: Make, script3: list[dict[str, Any]],
                               tmp_path: Path) -> None:
    root = make_study(script3)
    _study.init(root)
    first = [(x["decision"], x.get("metric")) for x in _study.loop(root, iterations=3)]
    other = tmp_path / "again"
    root.rename(other)
    root = make_study(script3)
    _study.init(root)
    assert [(x["decision"], x.get("metric")) for x in _study.loop(root, iterations=3)] == first


def test_untracked_byproducts_are_left_out(make_study: Make) -> None:
    from .conftest import train
    root = make_study([{"write": {"train.py": train(DEGREE=3, EPOCHS=60),
                                  "__pycache__/train.cpython-313.pyc": "x", "notes.txt": "n"}}])
    _study.init(root)
    (line,) = _study.loop(root, iterations=1)
    assert line["decision"] == "keep"
    assert git(root, "show", "--name-only", "--format=", line["commit"]).split() == ["train.py"]


def test_plateau_stops_the_loop(make_study: Make) -> None:
    root = make_study([], **{"plateau = 8": "plateau = 2"})
    _study.init(root)
    assert len(_study.loop(root, iterations=5)) == 2


def test_crash_is_recorded(make_study: Make) -> None:
    from .conftest import train
    root = make_study([{"write": {"train.py": train(DEGREE="undefined_name")}}])
    _study.init(root)
    (line,) = _study.loop(root, iterations=1)
    assert line["decision"] == "crash" and "metric" not in line


def test_timeout_is_recorded(make_study: Make) -> None:
    from .conftest import train
    slow = train().replace("def fit(", "import time\ntime.sleep(5)\n\n\ndef fit(")
    root = make_study([{"write": {"train.py": slow}}],
                      **{"run_seconds = 120": "run_seconds = 1",
                         "noise_seeds = 5": "noise_seeds = 2"})
    _study.init(root)
    (line,) = _study.loop(root, iterations=1)
    assert line["decision"] == "timeout"


def test_full_study_ends_with_silent_osaudit(make_study: Make,
                                             script3: list[dict[str, Any]]) -> None:
    root = make_study(script3)
    _study.init(root)
    _study.loop(root, iterations=3)
    verdict = _study.confirm(root)
    assert verdict.decision == "GO"
    assert verdict.comparison["n"] == 14 and verdict.comparison["p_value"] < 0.01
    [test] = _ledger.tests(root)  # the first test of the study's false-discovery budget
    assert test["claim"] == "r0" and test["rejected"] and test["alpha"] < 0.05
    code, out = report(root)
    assert out == ""
    assert code == 0
    findings = json.loads(audit(root, "study", "--json").stdout)
    assert findings == []
    confirm = json.loads((root / "results" / "confirm-r0.json").read_text())
    assert confirm["provenance"]["mode"] == "confirmatory"
    assert "DEGREE = 1" in (root / "arms" / "r0-baseline" / "train.py").read_text()
    assert "DEGREE = 3" in (root / "arms" / "r0-best" / "train.py").read_text()
    assert "[[numbers.derive]]" not in (root / "osaudit.toml").read_text()  # signs are read
    assert "-0.0" in (root / "REPORT.md").read_text()
    r = subprocess.run([sys.executable, "-m", "autoresearch", "report"], cwd=root,
                       capture_output=True, text=True, check=False)
    assert (r.returncode, r.stdout) == (0, "")


def test_confirm_refuses_without_keep(make_study: Make) -> None:
    root = make_study([])
    _study.init(root)
    _study.loop(root, iterations=1)
    with pytest.raises(_study.Refused, match="nothing to confirm"):
        _study.confirm(root)


def test_config_refuses_explore_equal_to_holdout(make_study: Make) -> None:
    root = make_study(**{'explore = "data/val.jsonl"': 'explore = "data/holdout-0.jsonl"'})
    with pytest.raises(ConfigError, match="same file"):
        _study.init(root)


def test_confirm_refused_when_holdout_was_explored(make_study: Make,
                                                    script3: list[dict[str, Any]]) -> None:
    """The negative case: the search read the round's held-out data, so osaudit refuses it."""
    root = make_study(script3[:1])
    _study.init(root)
    _study.loop(root, iterations=1)
    log = _study.log_path(root)
    seen = 'data_seen = ["data/val.jsonl", "data/holdout-0.jsonl"]'
    text = (root / log).read_text().replace('data_seen = ["data/val.jsonl"]', seen)
    (root / log).write_text(text)
    git(root, "commit", "-qam", "the search also looked at the held-out data")
    head = git(root, "rev-parse", "HEAD")
    with pytest.raises(_study.Refused, match="data-reused"):
        _study.confirm(root)
    assert git(root, "rev-parse", "HEAD") == head  # nothing registered
    assert git(root, "status", "--porcelain") == ""


def test_experiment_paths_are_relative_to_the_study_root(make_study: Make,
                                                         script3: list[dict[str, Any]]) -> None:
    """ar/experiment.toml names files with one base, the study's root (not ar/)."""
    import tomllib
    root = make_study(script3)
    _study.init(root)
    _study.loop(root, iterations=3)
    _study.confirm(root)
    report(root)
    exp = tomllib.loads((root / "ar" / "experiment.toml").read_text())
    paths = [*exp["code"], *exp["exploration_log"], *exp.get("prereg", [])]
    paths += [p for r in exp["runs"] for p in (*r["code"], *r["results"])]
    paths += [v["results"] for v in exp.get("verdict", [])]
    paths += [e["findings"].split("#")[0] for e in exp["evidence"]]
    assert paths and all((root / p).exists() for p in paths), [
        p for p in paths if not (root / p).exists()]
    anchors = {e["findings"].split("#")[1] for e in exp["evidence"]}
    assert {"search-exploratory", "round-r0-confirmatory"} <= anchors
