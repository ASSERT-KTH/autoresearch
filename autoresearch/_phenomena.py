"""`ar discover [ROUND]`: a confirmed round becomes a phenomenon, and its explanations ideas.

A round that ended GO confirmed an effect: its best arm beats its baseline on held-out data. The
reader role gets the diff between the two arms and the confirmed comparison, and returns a
one-sentence statement of the family of changes that produced it, plus child ideas (an
explanation, a law, a contradiction, a test of generality), each with the claim it would make.

`ar` writes the statement as `claims/phenomenon-r<k>.toml` (claim-v1, kind phenomenon), writes
the children into ideas/, and vets each one (`ar vet`). Only the children whose claims survive
the literature check are exported, as idea-v1 files, into `[discovery] export` (another
project's idea folder, e.g. latent-programs' `latent-space/ideas/`), never written there before,
and appended to that folder's `queue.toml`.
A phenomenon names an effect; it explains nothing: explanations are its children.
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from . import _claims, _git, _ideas, _ledger, _lit, _vet
from ._config import load
from ._schema import url, validate
from ._study import StudyError, _clean, confirm_results
from ._toml import dumps

PURPOSES = ("explanation", "external-validity", "open-question")
MAX_DIFF = 40_000


def reply_schema(n: int) -> dict[str, Any]:
    return {
        "type": "object", "required": ["statement", "children"],
        "properties": {
            "statement": {"type": "string", "minLength": 20,
                          "description": "The family of changes and the effect they cause, in "
                                         "one sentence: what was confirmed, no explanation"},
            "children": {"type": "array", "maxItems": n, "items": {
                "type": "object", "required": ["title", "question", "claim", "purpose"],
                "properties": {
                    "title": {"type": "string", "minLength": 3},
                    "question": {"type": "string", "minLength": 10},
                    "claim": {"type": "string", "minLength": 20,
                              "description": "The claim the idea would make if it held, one "
                                             "sentence: checked against the literature"},
                    "purpose": {"enum": list(PURPOSES)}}}}}}


@dataclass
class Discovery:
    round: int
    claim: str
    statement: str
    children: list[_vet.Outcome] = field(default_factory=list)
    exported: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        return ([f"round {self.round}: phenomenon {self.claim}: {self.statement}"]
                + [o.line() for o in self.children]
                + [f"exported {p}" for p in self.exported])


def go_rounds(root: Path) -> list[int]:
    return [int(t["claim"][1:]) for t in _ledger.tests(root)
            if t["claim"].startswith("r") and t["claim"][1:].isdigit() and t["rejected"]]


def ident(k: int) -> str:
    return f"phenomenon-r{k}"


def undiscovered(root: Path) -> list[int]:
    return [k for k in go_rounds(root) if not (root / _claims.path(ident(k))).exists()]


def arms_diff(root: Path, k: int) -> str:
    r = subprocess.run(["git", "diff", "--no-index", "--no-color", f"arms/r{k}-baseline",
                        f"arms/r{k}-best"], cwd=root, capture_output=True, text=True,
                       check=False)
    return r.stdout[:MAX_DIFF]


def payload(cfg_objective: dict[str, Any], k: int, diff: str, comparison: dict[str, Any],
            n: int) -> dict[str, Any]:
    return {"task": "phenomenon", "label": f"{ident(k)}", "attempt": 1, "try": 1,
            "idea": {"id": ident(k)}, "round": k, "objective": cfg_objective,
            "confirmed": {x: comparison.get(x) for x in ("arm", "against", "n", "diff_mean",
                                                         "p_value")},
            "diff": diff, "max_children": n, "reply_schema": reply_schema(n)}


def discover(root: Path, k: int | None = None, agent: str | None = None,
             fetch: _lit.Fetch = _lit.fetch) -> Discovery:
    from ._agents import backend

    cfg = load(root)
    if cfg.novelty is None:
        raise StudyError("ar discover vets every child idea: autoresearch.toml needs [novelty]")
    if k is None:
        todo = undiscovered(root)
        if not todo:
            raise StudyError("no confirmed round without its phenomenon")
        k = todo[0]
    if k not in go_rounds(root):
        raise StudyError(f"round {k} did not end GO: there is no confirmed effect")
    cid = ident(k)
    if (root / _claims.path(cid)).exists():
        raise StudyError(f"{_claims.path(cid)} exists: round {k} is discovered")
    _clean(root)
    disc = cfg.discovery
    res_rel = confirm_results(k)
    res = json.loads((root / res_rel).read_text())
    comparison = res["comparison"]
    reader = cfg.reader()
    run = backend(reader, agent).run(
        _vet._workspace(), payload(cfg.raw["objective"], k, arms_diff(root, k), comparison,
                                   disc["children"]),
        int(reader.agent.get("timeout_seconds", 900)))
    reply = run.reply
    if not run.ok:
        raise StudyError(f"reader failed: {run.reason}")
    statement, children = reply.get("statement"), reply.get("children")
    if not isinstance(statement, str) or len(statement) < 20 or not isinstance(children, list):
        raise StudyError("the reader's reply has no statement or no children list")
    section = f"../REPORT.md#round-r{k}-confirmatory"
    proposed = [{**c, "explains": [section]} for c in children[:disc["children"]]
                if isinstance(c, dict)]
    written, problems = _ideas.add(root, proposed, res["provenance"]["study"])
    if problems:
        raise StudyError("children refused: " + "; ".join(problems))
    claim = {"schema": url("claim-v1"), "id": cid, "kind": "phenomenon",
             "statement": statement,
             "phenomenon": {"round": k, "prereg": res["provenance"]["study"],
                            "results": res_rel,
                            "effect": {x: comparison[x] for x in ("n", "diff_mean", "p_value")},
                            "children": written}}
    if errs := validate(claim, "claim-v1"):
        raise StudyError(f"{_claims.path(cid)}: " + "; ".join(errs))
    (root / _claims.DIR).mkdir(exist_ok=True)
    (root / _claims.path(cid)).write_text(dumps(claim))
    _git.commit_all(root, f"ar: round {k} is phenomenon {cid}, with {len(written)} child ideas")
    out = Discovery(k, cid, statement)
    for i in written:
        out.children.append(_vet.vet(root, i, None, fetch))
    for o in out.children:
        if o.status == "launchable" and disc["export"]:
            out.exported.append(export(root, o.idea, Path(disc["export"])))
    return out


def export(root: Path, idea_id: str, into: Path) -> str:
    """Copy a vetted idea into another project's idea folder, under a name not taken there,
    and append it to that folder's queue.toml (created if absent)."""
    doc = _ideas.load(root, idea_id)
    into = into if into.is_absolute() else root / into
    into.mkdir(parents=True, exist_ok=True)
    name = _ideas.slug(doc["id"], {p.stem for p in into.glob("*.toml")})
    doc = {**doc, "id": name, "added": date.today().isoformat(),
           "origin": [*doc["origin"], f"autoresearch: {root.name}/ideas/{idea_id}.toml"]}
    if errs := validate(doc, "idea-v1"):
        raise StudyError(f"export of {idea_id}: " + "; ".join(errs))
    (into / f"{name}.toml").write_text(dumps(doc))
    queue = into / "queue.toml"  # idea-queue-v1: every open idea is queued
    order = list(tomllib.loads(queue.read_text())["order"]) if queue.exists() else []
    queue.write_text(dumps({"schema": url("idea-queue-v1"), "order": [*order, name]}))
    return str(into / f"{name}.toml")
