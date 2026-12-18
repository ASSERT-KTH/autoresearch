"""The payload an agent gets: built by code from the study's structured state, nothing else.

The prompt is the payload as JSON behind a fixed header derived from it; no prompt file exists.
"""

from __future__ import annotations

import json
from typing import Any

from .._config import Config
from . import REPLY_SCHEMA

HISTORY = 20


def build(cfg: Config, n: int, lines: list[dict[str, Any]], idea: dict[str, Any] | None,
          best: float, threshold: float) -> dict[str, Any]:
    keep = ("n", "decision", "metric", "idea", "reason")
    return {
        "attempt": n,
        "objective": cfg.raw["objective"],
        "best": best,
        "keep_threshold": threshold,
        "editable": cfg.mutable,
        "frozen": cfg.frozen,
        "measure": {"command": cfg.command, "data": cfg.explore},
        "controls": cfg.controls,
        "history": [{k: x.get(k) for k in keep} for x in lines[-HISTORY:]],
        "idea": idea,
        "reply_schema": REPLY_SCHEMA,
    }


def prompt(payload: dict[str, Any]) -> str:
    if payload.get("task") == "novelty":
        return novelty_prompt(payload)
    if payload.get("task") == "phenomenon":
        return phenomenon_prompt(payload)
    o = payload["objective"]
    header = (
        f"Automated research loop, attempt {payload['attempt']}. "
        f"Edit only files matching {payload['editable']} in the current directory so that "
        f"`{o['metric']}` ({o['direction']}) beats {payload['best']:.6g} by more than "
        f"{payload['keep_threshold']:.3g} when `measure.command` runs on `measure.data`"
        + (", while every metric in `controls` stays within its expect ± tolerance (an "
           "attempt that moves one is rejected)" if payload.get("controls") else "") + ". "
        "Do not commit. End with one JSON object matching `reply_schema`. Payload:\n"
    )
    return header + json.dumps(payload, indent=1)


def phenomenon_prompt(payload: dict[str, Any]) -> str:
    header = (
        "A search round confirmed an effect on held-out data (`confirmed`, objective in "
        "`objective`): its best arm beats its baseline, and `diff` is the change between them. "
        "State in `statement` the family of changes and the effect, in one sentence: what was "
        "confirmed, no mechanism. Then propose at most `max_children` child ideas that would "
        "turn it into knowledge: an explanation (why it happens), a law (how it scales), a "
        "contradiction (a published claim it bears on), a test of generality. Each has the "
        "`claim` it would make if it held, in one sentence: every claim is checked against the "
        "literature before it is tried. Edit no file. End with one JSON object matching "
        "`reply_schema`. Payload:\n"
    )
    return header + json.dumps(payload, indent=1)


def novelty_prompt(payload: dict[str, Any]) -> str:
    header = (
        "Novelty check, before any experiment is designed. Is `idea.claim` already known? "
        "Search the literature with every engine you can use: each command in `search` "
        "(QUERY replaced by your query) and your own web search, with several queries. Read "
        "the closest open-access papers in full, each from a URL of a type in `readable` "
        "(never an abstract page); give at least `min_papers` of them, unless none is close "
        "(verdict `novel to our knowledge`). For each paper, `quotes` are passages copied "
        "verbatim from the text at its `url`: they are checked by fetching it, and a precheck "
        "with one missing quote is refused. Verdict: one or two labels of the scale in "
        "`reply_schema`. With `known, new setting`, add `rewrite`: the claim restated as its "
        "delta, in one sentence. `refused` lists what was refused in your previous turn. Edit "
        "no file. End with one JSON object matching `reply_schema`. Payload:\n"
    )
    return header + json.dumps(payload, indent=1)
