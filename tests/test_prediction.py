"""Prediction claims: a committed predictor against baselines, on items drawn after the
registration and labelled by execution."""

from __future__ import annotations

import json
from typing import Any

import pytest

from autoresearch import _claims, _ledger, _study
from autoresearch._report import report

from .conftest import git
from .test_claims import study  # noqa: F401  (fixture)

SCORE = '''"""Accuracy of a predictor of the model's wrong answer, on 400 items a seed draws.
The planted model errs by +1 on multiples of 3 and by -1 elsewhere (the execution label)."""
import importlib.util, json, random, sys
spec = importlib.util.spec_from_file_location("p", sys.argv[1])
mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
rng = random.Random(int(sys.argv[2]))
items = [rng.randrange(100) for _ in range(400)]
wrong = [x + 1 if x % 3 == 0 else x - 1 for x in items]
print(json.dumps({"accuracy": sum(mod.predict(x, rng) == w for x, w in zip(items, wrong)) / 400}))
'''
PREDICTORS = {
    "preds/rule.py": "def predict(x, rng):\n    return x + 1 if x % 3 == 0 else x - 1\n",
    "preds/majority.py": "def predict(x, rng):\n    return x - 1\n",
    "preds/same.py": "def predict(x, rng):\n    return x - 1\n",
    "preds/coin.py": "def predict(x, rng):\n    return x + rng.choice((1, -1))\n",
}


def claim(ident: str, predictor: str, baselines: list[str], seeds: int = 10) -> dict[str, Any]:
    return {"schema": "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/"
            "claim-v1.json", "id": ident, "kind": "prediction",
            "statement": "The model errs by +1 on multiples of 3 and by -1 elsewhere.",
            "prediction": {"command": ["python3", "score.py", "{predictor}", "{seed}"],
                           "metric": "accuracy", "predictor": predictor,
                           "baselines": baselines, "seeds": seeds}}


def make(study: Any, *claims: dict[str, Any]) -> Any:  # noqa: F811
    root = study()
    (root / "score.py").write_text(SCORE)
    for p, text in PREDICTORS.items():
        (root / p).parent.mkdir(exist_ok=True)
        (root / p).write_text(text)
    from autoresearch._toml import dumps
    for c in claims:
        (root / "claims" / f"{c['id']}.toml").write_text(dumps(c))
    git(root, "add", "-A")
    git(root, "commit", "-qm", "predictors and claims")
    return root


@pytest.mark.parametrize(("predictor", "verdict"), [
    ("preds/rule.py", "predicts"),      # known-positive: the planted rule
    ("preds/coin.py", "no better"),     # known-negative: a random predictor
    ("preds/same.py", "no better"),     # boundary: equal to the baseline, p = 1
])
def test_prediction_verdicts(study: Any, predictor: str, verdict: str) -> None:  # noqa: F811
    root = make(study, claim("errs", predictor, ["preds/majority.py"]))
    v = _claims.run(root, "errs")
    r = json.loads((root / v.results).read_text())
    assert v.verdict == verdict, r
    [t] = _ledger.tests(root)
    assert t["rejected"] is (verdict == "predicts") and r["alpha"] == t["alpha"]
    if predictor == "preds/same.py":
        assert r["p_value"] == 1.0 >= t["alpha"]
    assert len(set(r["seeds"])) == 10  # drawn at run time


def test_a_predictor_must_beat_every_baseline(study: Any) -> None:  # noqa: F811
    root = make(study, claim("errs", "preds/majority.py", ["preds/coin.py", "preds/rule.py"]))
    v = _claims.run(root, "errs")
    r = json.loads((root / v.results).read_text())
    assert r["baselines"][0]["p"] < r["alpha"] <= r["baselines"][1]["p"]  # beats coin only
    assert v.verdict == "no better"


def test_uncommitted_predictor_is_refused(study: Any) -> None:  # noqa: F811
    root = make(study, claim("errs", "preds/new.py", ["preds/majority.py"]))
    with pytest.raises(_study.StudyError, match="not committed"):
        _claims.run(root, "errs")


def test_report_with_a_prediction(study: Any) -> None:  # noqa: F811
    root = make(study, claim("errs", "preds/rule.py", ["preds/majority.py", "preds/coin.py"]))
    _claims.run(root, "errs")
    assert report(root) == (0, "")
    assert "## Claim errs (confirmatory)" in (root / "REPORT.md").read_text()
