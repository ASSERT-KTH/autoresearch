"""`ar recheck`: every judged claim rerun with other parameters; exactly the claims that
depend on the changed parameter flip, and each flip is registered anew, never edited."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from typing import Any

import pytest

from autoresearch import _claims, _study
from autoresearch._report import report

from .test_claims import contra, law, study  # noqa: F401  (fixture)


def model_law() -> dict[str, Any]:  # the planted "model" decides the truth
    c = law("power", max_width=1000.0)
    c["law"]["command"] = ["python3", "measure.py", "{model}", "{x}", "{seed}"]
    c["params"] = {"model": "power"}
    return c


def test_recheck_flips_exactly_the_dependent_claim(study: Any) -> None:  # noqa: F811
    root = study(model_law(), contra("steer", "nl=1:0.1,code=0:0.1"))
    assert _claims.run(root, "power-law").verdict == "holds"
    assert _claims.run(root, "steer").verdict == "contradicts"
    before = (root / "claims" / "power-law.toml").read_text()
    rs = {r.claim: r for r in _claims.recheck(root, {"model": "saturating"})}
    assert (rs["power-law"].was, rs["power-law"].now, rs["power-law"].flipped) == (
        "holds", "refuted", True)
    assert (rs["steer"].now, rs["steer"].flipped) == ("contradicts", False)
    assert (root / "claims" / "power-law.toml").read_text() == before  # never edited
    new = tomllib.loads((root / "claims" / "power-law-model-saturating.toml").read_text())
    assert new["params"] == {"model": "saturating"} and rs["power-law"].registered == new["id"]
    r = json.loads((root / rs["steer"].results).read_text())
    assert r["provenance"]["mode"] == "exploratory"
    assert min(r["attacked_setting"]["values"]) != min(json.loads(
        (root / "results" / "claim-steer.json").read_text())["attacked_setting"]["values"])
    # the flipped claim is a registration of its own: its confirmatory test
    assert _claims.run(root, "power-law-model-saturating").verdict == "refuted"
    # a second recheck reuses its results and registers nothing twice
    again = _claims.recheck(root, {"model": "saturating"})
    assert [r.claim for r in again] == ["power-law", "steer"]
    assert report(root) == (0, "")


def test_recheck_needs_a_param(study: Any) -> None:  # noqa: F811
    root = study(model_law())
    with pytest.raises(_study.StudyError, match="--param"):
        _claims.recheck(root, {})


def test_recheck_cli(study: Any) -> None:  # noqa: F811
    root = study(model_law())
    _claims.run(root, "power-law")
    r = subprocess.run([sys.executable, "-m", "autoresearch", "recheck", "--param",
                        "model=power", "--label", "same"], cwd=root, capture_output=True,
                       text=True, check=False)
    assert (r.returncode, r.stdout.strip()) == (
        0, "claim power-law: holds, as before (results/recheck-same-power-law.json)"), r.stderr
