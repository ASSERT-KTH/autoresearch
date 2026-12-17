"""`ar discover`: a GO round becomes a phenomenon; its child ideas are vetted, and only those
whose claims survive the literature check are exported to another project's idea folder."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from autoresearch import _claims, _ideas, _phenomena, _study
from autoresearch._report import report

from .conftest import Make
from .test_vet import fetch, precheck

STATEMENT = "Raising the polynomial degree of the fit lowers held-out error on the toy data."
CHILDREN = [
    {"title": "Why a cubic fits", "question": "Is the generator cubic?", "purpose": "explanation",
     "claim": "The toy data generator is a cubic polynomial, so degree 3 is its exact form."},
    {"title": "Degree law", "question": "How does error fall with degree?",
     "purpose": "open-question",
     "claim": "Held-out error falls as a power of the degree until the generator's degree."},
]


def survives() -> dict[str, Any]:
    return {"reply": {"precheck": precheck(verdict=["novel to our knowledge"])}}


def known() -> dict[str, Any]:
    return {"reply": {"precheck": precheck(verdict=["known"])}}


@pytest.fixture
def go_round(make_study: Make, script3: list[dict[str, Any]], tmp_path: Path) -> Any:
    def make(reader: dict[str, Any], discovery: bool = True) -> Path:
        script = tmp_path / "reader.json"
        script.write_text(json.dumps(reader))
        disc = (f'[discovery]\nchildren = 2\nexport = "{tmp_path / "other" / "ideas"}"\n\n'
                if discovery else "")
        root = make_study(script3, **{"[budget]\n": (
            f'[novelty]\nmin_papers = 1\n[novelty.reader]\nbackend = "scripted"\n'
            f'args = ["{script}"]\n\n{disc}[budget]\n')})
        _study.init(root)
        _study.loop(root, iterations=3)
        assert _study.confirm(root).decision == "GO"
        return root
    return make


def test_go_round_becomes_a_phenomenon_with_vetted_children(go_round: Any,
                                                            tmp_path: Path) -> None:
    root = go_round({"phenomenon-r0": [{"reply": {"statement": STATEMENT,
                                                  "children": CHILDREN}}],
                     "why-a-cubic-fits": [survives()], "degree-law": [known()]})
    other = tmp_path / "other" / "ideas"
    other.mkdir(parents=True)
    (other / "queue.toml").write_text(
        'schema = "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/'
        'idea-queue-v1.json"\norder = ["old-idea"]\n')
    d = _phenomena.discover(root, fetch=fetch)
    c = tomllib.loads((root / "claims" / "phenomenon-r0.toml").read_text())
    assert c["kind"] == "phenomenon" and c["statement"] == STATEMENT
    assert c["phenomenon"]["children"] == ["why-a-cubic-fits", "degree-law"]
    assert c["phenomenon"]["effect"]["p_value"] < 0.01
    assert [o.status for o in d.children] == ["launchable", "dropped"]
    exported = sorted((tmp_path / "other" / "ideas").glob("*.toml"))
    assert [p.name for p in exported] == ["queue.toml", "why-a-cubic-fits.toml"]
    queue = tomllib.loads(exported.pop(0).read_text())
    assert queue["order"] == ["old-idea", "why-a-cubic-fits"]  # only the survivor, queued
    x = tomllib.loads(exported[0].read_text())
    assert x["purpose"] == "explanation" and x["precheck"]["verified"]
    assert x["origin"][0].startswith("prereg/")
    assert _ideas.load(root, "why-a-cubic-fits")["explains"] == [
        "../REPORT.md#round-r0-confirmatory"]
    assert _phenomena.undiscovered(root) == []
    with pytest.raises(_study.StudyError, match="phenomenon"):
        _claims.run(root, "phenomenon-r0")
    assert report(root) == (0, "")
    assert "## Phenomenon phenomenon-r0 (exploratory)" in (root / "REPORT.md").read_text()


def test_a_round_that_did_not_go_has_no_phenomenon(go_round: Any) -> None:
    root = go_round({})
    with pytest.raises(_study.StudyError, match="did not end GO"):
        _phenomena.discover(root, 1, fetch=fetch)


def test_reader_without_children_list_is_refused(go_round: Any) -> None:
    root = go_round({"phenomenon-r0": [{"reply": {"statement": STATEMENT}}]})
    with pytest.raises(_study.StudyError, match="no children list"):
        _phenomena.discover(root, fetch=fetch)
    assert not (root / "claims" / "phenomenon-r0.toml").exists()


def test_forever_discovers_after_a_go(make_study: Make, script3: list[dict[str, Any]],
                                      tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from autoresearch import _forever

    script = tmp_path / "reader.json"
    script.write_text(json.dumps({"phenomenon-r0": [{"reply": {"statement": STATEMENT,
                                                               "children": CHILDREN[:1]}}],
                                  "why-a-cubic-fits": [survives()]}))
    root = make_study(script3, **{"[budget]\n": (
        f'[novelty]\nmin_papers = 1\n[novelty.reader]\nbackend = "scripted"\n'
        f'args = ["{script}"]\n\n[discovery]\nchildren = 1\n\n[budget]\n')})
    real = _phenomena.discover
    monkeypatch.setattr(_phenomena, "discover",
                        lambda root, k=None, agent=None: real(root, k, agent, fetch))
    said: list[str] = []
    _forever.forever(root, rounds=1, attempts=3, say=said.append)
    assert any(s.startswith("round 0: phenomenon phenomenon-r0") for s in said), said
    assert any(s.startswith("vet why-a-cubic-fits: launchable") for s in said), said


def test_doctor_discovery_needs_novelty(make_study: Make) -> None:
    from autoresearch import _doctor

    disc = '[discovery]\nexport = "/nonexistent/x/ideas"\n\n[budget]\n'
    root = make_study(**{"[budget]\n": disc})
    rules = [f.rule for f in _doctor.check(root)]
    assert rules.count("doctor/discovery") == 2
