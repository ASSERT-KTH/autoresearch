"""[[controls]]: control metrics that a keep must leave in their bands, checked at the baseline,
on every candidate keep and at confirmation (on the held-out data)."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

import pytest

from autoresearch import _doctor, _run, _study
from autoresearch._config import ConfigError, load

from .conftest import Make, git, train

CONTROL = '[[controls]]\nname = "leak"\nmetric = "leak"\nexpect = 0.0\ntolerance = 0.1\n\n'

# The toy's evaluator, printing a control besides the score: `leak`, which train.py sets by
# LEAK (on every data) or LEAK_HELD (on held-out data only); 0 unless set.
EVAL = '''"""Frozen: the evaluator, with a control metric."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import prepare  # noqa: E402
import train  # noqa: E402
p = argparse.ArgumentParser()
p.add_argument("--seed", type=int, required=True)
p.add_argument("data")
a = p.parse_args()
w = train.fit(prepare.train_rows(), a.seed)
held = prepare.load(a.data)
mse = sum((train.predict(w, x) - y) ** 2 for x, y in held) / len(held)
leak = getattr(train, "LEAK_HELD", 0.0) if "holdout" in a.data else getattr(train, "LEAK", 0.0)
print(json.dumps({"score": -mse, "leak": leak}))
'''


def study(make_study: Make, *edits: str, default_leak: float = 0.0) -> Path:
    script = [{"write": {"train.py": e}, "reply": {"summary": "edit"}} for e in edits]
    root = make_study(script, **{"[confirm]\n": CONTROL + "[confirm]\n"})
    (root / "experiments" / "eval.py").write_text(EVAL)
    (root / "train.py").write_text((root / "train.py").read_text() + f"\nLEAK = {default_leak}\n")
    git(root, "commit", "-qam", "the evaluator prints a control")
    return root


def better(**extra: float) -> str:
    """The degree-3 model, which the search keeps, plus control-moving constants."""
    return train(DEGREE=3, EPOCHS=60) + "".join(f"\n{k} = {v}\n" for k, v in extra.items())


def test_instrument_reports_controls(tmp_path: Path) -> None:
    (tmp_path / "run.py").write_text(
        "import json, sys\nprint(json.dumps({'score': int(sys.argv[1]), 'leak': 0.5}))\n")
    (tmp_path / "data.txt").write_text("x\n")
    instrument = tmp_path / "ar_compare.py"
    instrument.write_text(files("autoresearch").joinpath("templates", "ar_compare.py")
                          .read_text())

    def run(*control: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(instrument), "--data", "data.txt", "--seeds",
                               "3", "--metric", "score", "--direction", "max", *control, "--",
                               sys.executable, "run.py", "{seed}"],
                              cwd=tmp_path, capture_output=True, text=True, check=False)

    head = json.loads(run("--control", "leak").stdout)["arms"]["head"]
    assert head["mean"] == 1.0 and head["controls"]["leak"]["mean"] == 0.5
    assert "controls" not in json.loads(run().stdout)["arms"]["head"]  # none asked
    missing = run("--control", "absent")
    assert missing.returncode != 0 and "'absent'" in missing.stderr


def test_controls_config(make_study: Make) -> None:
    twice = make_study(**{"[confirm]\n": CONTROL + CONTROL + "[confirm]\n"})
    with pytest.raises(ConfigError, match="same name"):
        load(twice)


def test_control_on_the_objective_is_refused(make_study: Make) -> None:
    root = make_study(**{"[confirm]\n": CONTROL.replace('metric = "leak"', 'metric = "score"')
                         + "[confirm]\n"})
    with pytest.raises(ConfigError, match="objective.metric"):
        load(root)


@pytest.mark.parametrize(("leak", "decision"), [(0.0, "keep"), (0.5, "rejected")])
def test_keep_that_moves_a_control_is_rejected(make_study: Make, leak: float,
                                               decision: str) -> None:
    root = study(make_study, better(LEAK=leak))
    _study.init(root)
    line = _study.step(root)
    assert line["decision"] == decision  # 0.0, in its band: the known-positive keep
    if decision == "rejected":
        assert line["reason"] == "control leak: leak 0.5 outside 0 ± 0.1"
        assert "DEGREE = 3" not in (root / "train.py").read_text()  # not merged
        assert json.loads((root / line["results"]).read_text())["arms"]["head"]["controls"]


def test_baseline_out_of_band_is_refused(make_study: Make) -> None:
    root = study(make_study, default_leak=0.5)
    with pytest.raises(_study.StudyError, match="the control is wrong, or the metric is gamed"):
        _study.init(root)


def test_old_instrument_rejects_every_attempt(make_study: Make) -> None:
    root = study(make_study, better())
    _study.init(root)
    path = root / _run.COMPARE
    path.write_text(path.read_text().replace("--control", "--no-such-flag"))
    git(root, "commit", "-qam", "an instrument before [[controls]]")
    found = [f for f in _doctor.check(root) if f.rule == "doctor/instrument"]
    assert len(found) == 1 and "predates [[controls]]" in found[0].message
    line = _study.step(root)
    assert line["decision"] == "rejected" and "predates [[controls]]" in line["reason"]


@pytest.mark.parametrize(("held", "verdict"), [(0.0, "GO"), (0.5, "STOP")])
def test_confirmation_needs_controls_in_band(make_study: Make, held: float,
                                             verdict: str) -> None:
    """A control that moves only on held-out data: the search keeps, the confirmation says."""
    root = study(make_study, better(LEAK_HELD=held))
    _study.init(root)
    assert _study.step(root)["decision"] == "keep"
    v = _study.confirm(root)
    assert v.decision == verdict and v.comparison["p_value"] < 0.01  # the metric did beat it
    prereg = (root / v.prereg).read_text()
    assert "|arms.best.controls.leak.mean - 0| <= 0.1" in prereg


def test_payload_names_the_controls(make_study: Make) -> None:
    from autoresearch._agents import _payload
    cfg = load(study(make_study))
    payload = _payload.build(cfg, 1, [], None, 0.0, 0.1)
    assert payload["controls"][0]["metric"] == "leak"
    assert "within its expect ± tolerance" in _payload.prompt(payload)


def test_report_says_which_control_stopped_a_round(make_study: Make) -> None:
    from autoresearch import _report
    root = study(make_study, better(LEAK_HELD=0.5))
    _study.init(root)
    _study.step(root)
    assert _study.confirm(root).decision == "STOP"
    code, out = _report.report(root)
    assert out == ""  # osaudit silent: no number in the text that is not a results value
    text = (root / "REPORT.md").read_text()
    assert "Verdict: STOP, whatever the difference: on this data the best commit moved " \
           "control leak out of its band." in text
