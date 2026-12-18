"""budget.total_seconds and budget.total_runs: the compute a study consumes, from the ledger;
`ar forever` stops cleanly once either is reached (exit 4), after confirming what it kept."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from autoresearch import _budget, _cli, _ledger, _service, _study
from autoresearch._config import load
from autoresearch._forever import forever

from .conftest import Make, git, train

KEEP = [{"write": {"train.py": train(DEGREE=3, EPOCHS=60)}, "reply": {"summary": "degree 3"}}]
RUNS = [{"write": {"train.py": train(EPOCHS=10 + i)}, "reply": {"summary": "epochs"}}
        for i in range(6)]  # attempts that run (an attempt that changes nothing runs nothing)


def budget(**caps: float) -> dict[str, str]:
    """make_study's edit adding budget.total_* (and plateau 8 stays)."""
    return {"plateau = 8": "plateau = 8\n" + "".join(f"{k} = {v}\n" for k, v in caps.items())}


def test_budget_recorded(make_study: Make) -> None:
    root = make_study(KEEP)
    _study.init(root)
    _study.step(root)
    v = _study.confirm(root)
    base, attempt = _ledger.read(root)
    assert base["runs"] == 5 and attempt["runs"] == 1  # noise_seeds, seeds_per_attempt
    assert base["seconds"] > 0 and attempt["seconds"] > 0
    [test] = _ledger.tests(root)
    assert test["runs"] == 28 and test["seconds"] > 0  # both arms' confirm_seeds
    s = _budget.spent(root)
    assert s.runs == 34 and s.seconds == pytest.approx(
        base["seconds"] + attempt["seconds"] + test["seconds"])
    assert v.decision == "GO"


def test_budget_stops_the_loop(make_study: Make) -> None:
    root = make_study(RUNS, **budget(total_runs=7))  # the baseline's 5, then two attempts
    _study.init(root)
    lines = _study.loop(root, iterations=6)
    assert len(lines) == 2
    assert _budget.over(load(root), root) == "budget spent: 7 runs of budget.total_runs 7"


def test_budget_stops_forever_after_confirming(make_study: Make) -> None:
    root = make_study(KEEP, **budget(total_runs=6))
    said: list[str] = []
    with pytest.raises(_budget.BudgetSpent):
        forever(root, say=said.append)
    assert any(s.startswith("round 0: GO") for s in said)  # what it kept was confirmed
    assert said[-1] == "budget spent: 34 runs of budget.total_runs 6"
    ledger = tomllib.loads((root / _ledger.PATH).read_text())
    assert [x["reason"] for x in ledger["stopped"]] == ["budget"]
    assert _ledger.round_of(_ledger.baseline(_ledger.read(root))) == 0  # no next round
    assert git(root, "status", "--porcelain") == ""


def test_budget_without_keep_stops_without_confirmation(make_study: Make,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    root = make_study([], **budget(total_seconds=0.001))
    with pytest.raises(SystemExit) as e:
        _cli.main(["--root", str(root), "forever"])
    assert e.value.code == 4 and "budget.total_seconds" in capsys.readouterr().err
    assert _ledger.tests(root) == []


def test_status_shows_spent_left_and_amended(make_study: Make,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    root = make_study([], **budget(total_runs=100))
    _study.init(root)
    st = _budget.status(load(root), root)
    assert st["runs"] == 5 and st["left_runs"] == 95 and "amended" not in st
    toml = root / "autoresearch.toml"
    toml.write_text(toml.read_text().replace("total_runs = 100", "total_runs = 1000"))
    git(root, "commit", "-qam", "more budget")
    with pytest.raises(SystemExit) as e:
        _cli.main(["--root", str(root), "status"])
    out = capsys.readouterr().out
    assert e.value.code == 0
    assert "5 runs of 1000 (995 left)" in out
    assert "budget.total_runs amended after the first attempt (was 100)" in out


def test_service_does_not_restart_a_spent_budget(make_study: Make) -> None:
    root = make_study([])
    assert "RestartPreventExitStatus=1 2 4" in _service.unit(root)


def test_no_cap_no_stop(make_study: Make, tmp_path: Path) -> None:
    root = make_study([])
    _study.init(root)
    assert _budget.over(load(root), root) is None
    assert "left" not in _budget.line(_budget.status(load(root), root))
