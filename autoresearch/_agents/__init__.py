"""Coding-agent backends: one protocol, a registry by name.

A backend edits files in a worktree, given a payload (a JSON object built by `ar` from the
study's structured state), and returns an `AgentRun`. What counts is the worktree's diff; the
reply may carry new ideas. A backend never commits: `ar` commits and judges the diff.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .._config import Config

# What an agent's reply must end with: one JSON object of this shape.
REPLY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["summary"],
    "properties": {
        "summary": {"type": "string", "description": "what was changed, one sentence"},
        "ideas": {"type": "array", "items": {
            "type": "object", "required": ["title", "question"],
            "properties": {"title": {"type": "string", "maxLength": 100},
                           "question": {"type": "string"},
                           "claim": {"type": "string", "minLength": 20, "description":
                                     "the claim it would make if it came out as hoped, one "
                                     "sentence (setting, quantity, direction): it is checked "
                                     "against the literature before the idea is tried"}}}},
    },
}


@dataclass
class AgentRun:
    ok: bool
    reason: str = ""
    reply: dict[str, Any] = field(default_factory=dict)
    transcript: str | None = None


class Backend(Protocol):
    name: str

    def run(self, worktree: Path, payload: dict[str, Any], timeout: int) -> AgentRun: ...


REGISTRY: dict[str, Callable[[Config], Backend]] = {}


def register(name: str) -> Callable[[Callable[[Config], Backend]], Callable[[Config], Backend]]:
    def deco(factory: Callable[[Config], Backend]) -> Callable[[Config], Backend]:
        REGISTRY[name] = factory
        return factory
    return deco


def backend(cfg: Config, name: str | None = None) -> Backend:
    from . import _claude_code, _command, _scripted  # noqa: F401  (registration)

    key = name or str(cfg.agent["backend"])
    if key not in REGISTRY:
        raise KeyError(f"unknown agent backend {key!r}; known: {', '.join(sorted(REGISTRY))}")
    return REGISTRY[key](cfg)


def last_json_object(text: str) -> dict[str, Any] | None:
    """The last JSON object in `text` (a reply may wrap it in prose or a code fence)."""
    dec = json.JSONDecoder()
    found, i = None, 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = dec.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict):
            found = obj
        i = end  # an object's nested objects are not candidates
    return found
