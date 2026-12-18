"""Claims the data could refute: laws judged on held-out points, contradictions with a
positive control and power. Each verdict is planted, then read back."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from autoresearch import _claims, _ledger, _lit, _study
from autoresearch._report import report
from autoresearch._toml import dumps

from .conftest import Make, git

MEASURE = '''"""A planted law: y(x) for a truth, with 1% multiplicative noise per seed."""
import json, math, random, sys
truth, x, seed = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
y = {"power": 3 * x ** 0.5, "saturating": 10 - 9 * math.exp(-x / 4)}[truth]
print(json.dumps({"y": y * (1 + random.Random(seed * 7919 + int(x * 1000)).gauss(0, 0.01))}))
'''
EFFECT = '''"""A planted effect per setting: mean and sd from the command line."""
import json, random, sys
setting, seed = sys.argv[1], int(sys.argv[2])
means = dict(kv.split("=") for kv in sys.argv[3].split(","))
mean, sd = (float(v) for v in means[setting].split(":"))
rng = random.Random(seed * 104729 + sum(map(ord, setting)))
print(json.dumps({"effect": rng.gauss(mean, sd)}))
'''
URL = "https://arxiv.org/html/2402.00002"
QUOTE = "Steering along the probe direction changes the model's output in every setting tested."
POINTS = [{"name": f"p{x}", "x": x} for x in (1, 2, 4, 8, 16, 32)]  # names with numbers


def law(truth: str, **change: Any) -> dict[str, Any]:
    body = {"command": ["python3", "measure.py", truth, "{x}", "{seed}"], "metric": "y",
            "points": POINTS, "fit": ["p1", "p2", "p4", "p8"], "heldout": ["p16", "p32"],
            "seeds": 3, "form": {"basis": ["1", "log(x)"], "y": "log"},
            "alternatives": [{"name": "affine", "basis": ["1", "x"]}], "max_width": 10.0}
    body.update(change)
    return {"schema": "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/"
            "claim-v1.json", "id": f"{truth}-law", "kind": "law",
            "statement": f"From Qwen2.5-Coder 0.5B to 32B, y grows as a power of x ({truth}).",
            "law": body}


def contra(ident: str, means: str, **change: Any) -> dict[str, Any]:
    body = {"paper": {"ref": "arXiv:2402.00002", "url": URL, "location": "Section 5",
                      "quote": QUOTE},
            "command": ["python3", "effect.py", "{setting}", "{seed}", means],
            "metric": "effect", "paper_setting": "nl", "attacked_setting": "code",
            "d0": 1.0, "seeds": 10}
    body.update(change)
    return {"schema": "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/"
            "claim-v1.json", "id": ident, "kind": "contradiction",
            "statement": "Steering along the probe direction does not change code outputs.",
            "contradiction": body}


@pytest.fixture
def study(make_study: Make, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(_lit, "fetch", lambda url: _lit.Text(url, f"... {QUOTE} ..."))

    def make(*claims: dict[str, Any]) -> Path:
        root = make_study(**{'"data/*"]': '"data/*", "measure.py", "effect.py"]'})
        (root / "measure.py").write_text(MEASURE)
        (root / "effect.py").write_text(EFFECT)
        git(root, "add", "-A")
        git(root, "commit", "-qm", "measurement scripts")
        _study.init(root)
        (root / "claims").mkdir()
        for c in claims:
            (root / "claims" / f"{c['id']}.toml").write_text(dumps(c))
        git(root, "add", "-A")
        git(root, "commit", "-qm", "claims registered", "--allow-empty")
        return root
    return make


def test_power_law_holds(study: Any) -> None:
    root = study(law("power"))
    v = _claims.run(root, "power-law")
    assert (v.verdict, v.decision) == ("holds", "GO"), v
    r = json.loads((root / v.results).read_text())
    assert all(h["inside"] for h in r["heldout"]) and r["better_alternatives"] == []
    assert _ledger.tests(root) == []  # a law does not spend the false-discovery budget
    assert git(root, "status", "--porcelain") == ""


def test_saturating_data_refute_the_power_law(study: Any) -> None:
    root = study(law("saturating", max_width=1000.0))
    v = _claims.run(root, "saturating-law")
    assert (v.verdict, v.decision) == ("refuted", "STOP")


def test_a_law_too_vague_to_refute_is_not_registered(study: Any) -> None:
    root = study(law("power", max_width=1e-6))
    with pytest.raises(_study.Refused, match="could not be refuted"):
        _claims.run(root, "power-law")
    assert not list((root / "prereg").glob("*claim*"))  # nothing registered


def test_an_uncommitted_claim_is_refused(study: Any) -> None:
    root = study(law("power"))
    p = root / "claims" / "power-law.toml"
    p.write_text(p.read_text().replace("seeds = 3", "seeds = 4"))
    with pytest.raises(_study.StudyError, match="must be committed, unchanged"):
        _claims.run(root, "power-law")


def test_interval_edge_counts_as_inside() -> None:  # boundary
    spec = importlib.util.spec_from_file_location(
        "ar_claim", Path(_claims.__file__).parent / "templates" / "ar_claim.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    held = [{"name": "p", "x": 2.0, "values": [1.0], "mean": 1.0}]  # exactly the low edge
    mod.points = lambda law, names: held  # type: ignore[attr-defined]
    fitted = {"intervals": [{"name": "p", "mean": 1.5, "low": 1.0, "high": 2.0}],
              "alternatives": [], "too_wide": []}
    out = mod.law_test({"id": "c", "law": {"heldout": ["p"]}}, fitted)
    assert out["verdict"] == "holds"


@pytest.mark.parametrize(("means", "change", "verdict"), [
    ("nl=1:0.1,code=1:0.1", {}, "supports"),                          # planted effect
    ("nl=1:0.1,code=0:0.1", {}, "contradicts"),                       # planted zero, powered
    ("nl=1:0.1,code=0:5", {"seeds": 4}, "inconclusive"),              # underpowered zero
    ("nl=0:0.1,code=0:0.1", {}, "inconclusive"),                      # broken positive control
    ("nl=1:0.1,code=-1:0.1", {}, "contradicts"),                      # the opposite sign
    ("nl=1:0.1,code=0:3", {"margin": 10.0}, "inconclusive"),          # margin > d0: power decides
])
def test_contradiction_verdicts(study: Any, means: str, change: dict[str, Any],
                                verdict: str) -> None:
    root = study(contra("steer", means, **change))
    v = _claims.run(root, "steer")
    assert v.verdict == verdict, json.loads((root / v.results).read_text())
    [t] = _ledger.tests(root)  # one test of the budget, at its LORD++ level
    assert t["claim"] == "steer" and t["alpha"] == _study.next_test.__globals__[
        "_fdr"].alpha_next([], 0.05)
    assert t["rejected"] is (verdict in ("contradicts", "supports"))


def test_a_quote_not_in_the_paper_is_refused(study: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    root = study(contra("steer", "nl=1:0.1,code=0:0.1"))
    monkeypatch.setattr(_lit, "fetch", lambda url: _lit.Text(url, "another text"))
    with pytest.raises(_study.Refused, match="quote is not in the text"):
        _claims.run(root, "steer")


def test_report_and_osaudit_with_claims(study: Any) -> None:
    root = study(law("power"), contra("steer", "nl=1:0.1,code=0:0.1"))
    _claims.run(root, "power-law")
    _claims.run(root, "steer")
    code, out = report(root)
    assert (code, out) == (0, ""), out
    text = (root / "REPORT.md").read_text()
    assert "## Claim power-law (confirmatory)" in text and "Verdict: contradicts." in text
    exp = (root / "ar" / "experiment.toml").read_text()
    assert 'name = "C-power-law"' in exp and 'name = "C-steer"' in exp
    r = subprocess.run([sys.executable, "-m", "osaudit", "study", "--json"], cwd=root,
                       capture_output=True, text=True, check=False)
    assert r.returncode in (0, 1)
