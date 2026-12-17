"""`ar vet`: a reader's precheck is trusted only once ar found its quotes in the papers."""

from __future__ import annotations

import json
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from autoresearch import _doctor, _ideas, _lit, _study, _vet
from autoresearch._config import load

from .conftest import Make, git, train

URL = "https://arxiv.org/html/2401.00001"
TEXT = ("Section 4. We find that linear probes decode the executed value of a variable from "
        "the residual stream of code models, even when the model's answer is wrong.")
QUOTE = "linear probes decode the executed value of a variable from the residual stream"
CLAIM = "In short integer programs, code models' hidden states hold the value they answer wrong."


def fetch(url: str) -> _lit.Text:
    if url != URL:
        raise _lit.LitError(f"{url}: not a URL type agents read in full")
    return _lit.Text(url, TEXT)


def precheck(**change: Any) -> dict[str, Any]:
    pre = {"date": date.today().isoformat(), "by": "reader", "engines": ["semantic-scholar"],
           "queries": ["probe value code model wrong answer"],
           "papers": [{"ref": "arXiv:2401.00001", "url": URL, "read_on": date.today().isoformat(),
                       "location": "Section 4", "quotes": [QUOTE]}],
           "verdict": ["known effect, new control"], "known": "Probes decode values (S4).",
           "ours": "The wrong answers as the control."}
    return {**pre, **change}


def reply(**change: Any) -> dict[str, Any]:
    return {"reply": {"precheck": precheck(**change)}}


@pytest.fixture
def study(make_study: Make, tmp_path: Path) -> Any:
    def make(reader: dict[str, list[dict[str, Any]]], **novelty: str) -> Path:
        script = tmp_path / "reader.json"
        script.write_text(json.dumps(reader))
        extra = "".join(f"{k} = {v}\n" for k, v in novelty.items())
        root = make_study(**{"[budget]\n": f'[novelty]\nmin_papers = 1\n{extra}'
                             f'[novelty.reader]\nbackend = "scripted"\nargs = ["{script}"]\n\n'
                             "[budget]\n"})
        _study.init(root)
        _ideas.add(root, [{"title": "values held, answers wrong", "question": "Probe it.",
                           "claim": CLAIM}], "operator")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "an idea")
        return root
    return make


IDEA = "values-held-answers-wrong"


def idea(root: Path, ident: str = IDEA) -> dict[str, Any]:
    return tomllib.loads((root / "ideas" / f"{ident}.toml").read_text())


def test_verified_precheck_makes_the_idea_launchable(study: Any) -> None:
    root = study({IDEA: [reply()]})
    o = _vet.vet(root, IDEA, fetch=fetch)
    assert o.status == "launchable", o
    pre = idea(root)["precheck"]
    assert pre["verified"]["digest"] == _vet.digest(pre)
    sha = pre["verified"]["texts"][0]["sha256"]
    assert (root / "lit" / f"{sha}.txt").read_text() == TEXT
    assert _vet.launchable(load(root), root, idea(root))
    assert git(root, "status", "--porcelain") == ""  # committed


def test_fabricated_quote_is_refused_then_dropped(study: Any) -> None:  # known-negative
    bad = reply(papers=[{**precheck()["papers"][0], "quotes": [QUOTE.replace("linear", "deep")]}])
    root = study({IDEA: [bad, bad]})
    outcomes = [_vet.vet(root, IDEA, fetch=fetch).status for _ in range(3)]
    assert outcomes == ["refused", "refused", "dropped"]
    x = idea(root)
    assert x["status"] == "dropped" and "not verifiable after 3 vets" in x["reason"]
    assert IDEA not in _ideas.queue(root)


def test_second_try_gets_the_refusals_and_can_fix_them(study: Any) -> None:
    bad = reply(papers=[{**precheck()["papers"][0], "url": "https://arxiv.org/abs/2401.00001"}])
    root = study({IDEA: [bad, reply()]})
    assert _vet.vet(root, IDEA, fetch=fetch).status == "launchable"


def test_too_few_papers_stale_search(study: Any) -> None:  # boundaries of the rules
    root = study({IDEA: [reply(papers=[], date="2020-01-01")]}, tries="1")
    o = _vet.vet(root, IDEA, fetch=fetch)
    assert o.status == "refused" and "not within 7 days" in o.detail
    assert "0 papers read" in idea(root)["notes"]


def test_novel_needs_no_paper(study: Any) -> None:
    root = study({IDEA: [reply(papers=[], verdict=["novel to our knowledge"],
                               known="nothing found")]})
    assert _vet.vet(root, IDEA, fetch=fetch).status == "launchable"


def test_known_is_dropped(study: Any) -> None:
    root = study({IDEA: [reply(verdict=["known"])]})
    assert _vet.vet(root, IDEA, fetch=fetch).status == "dropped"
    assert idea(root)["reason"].startswith("precheck `known`")


def test_known_new_setting_is_rewritten_as_its_delta(study: Any) -> None:
    delta = "In short integer programs, wrong answers are a control for value probes."
    r = reply(verdict=["known, new setting"])
    r["reply"]["rewrite"] = delta
    root = study({IDEA: [r]})
    o = _vet.vet(root, IDEA, fetch=fetch)
    assert o.status == "rewritten" and o.child
    child = idea(root, o.child)
    assert child["claim"] == delta and child["origin"] == [f"ideas/{IDEA}.toml"]
    assert "precheck" not in child and _ideas.queue(root) == [o.child]
    assert idea(root)["status"] == "dropped"
    assert _vet.pending(load(root), root) == [o.child]  # vetted in its turn


def test_hand_edited_precheck_is_found(study: Any) -> None:
    root = study({IDEA: [reply()]})
    _vet.vet(root, IDEA, fetch=fetch)
    path = root / "ideas" / f"{IDEA}.toml"
    path.write_text(path.read_text().replace("known effect, new control", "contradicts"))
    git(root, "commit", "-qam", "hand edit")
    x = idea(root)
    assert "precheck edited after verification (digest differs)" in _vet.check(root, x)
    assert not _vet.launchable(load(root), root, x)
    assert any(f.rule == "doctor/precheck" for f in _doctor._novelty(load(root), root))


def test_no_claim_is_dropped(study: Any) -> None:
    root = study({})
    _ideas.add(root, [{"title": "no claim here", "question": "Try it."}], "operator")
    assert _vet.vet(root, "no-claim-here", fetch=fetch).status == "dropped"


def test_step_launches_only_vetted_ideas(study: Any, tmp_path: Path) -> None:
    root = study({IDEA: [reply()]})
    _ideas.add(root, [{"title": "not vetted yet", "question": "Try.", "claim": CLAIM}],
               "operator")
    _vet.vet(root, IDEA, fetch=fetch)
    q = _ideas.queue(root)
    _ideas.write_queue(root, ["not-vetted-yet", *[i for i in q if i != "not-vetted-yet"]])
    git(root, "commit", "-qam", "unvetted first")
    (tmp_path / "script.json").write_text(json.dumps([{"write": {"train.py": train(DEGREE=2)}}]))
    line = _study.step(root)
    assert line["idea"] == IDEA  # the unvetted head of the queue was skipped
