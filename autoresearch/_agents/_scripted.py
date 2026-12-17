"""`scripted`: replays a fixed sequence of edits, for tests and dry runs.

`agent.args = ["SCRIPT.json"]`; the script is a list, item k for attempt k+1:
{"write": {PATH: CONTENT}, "delete": [PATH], "reply": {...}}. Past the end, nothing changes.
A reader's script is an object: idea id -> list of steps, item k for its try k+1.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .._config import Config
from . import AgentRun, register


class Scripted:
    name = "scripted"

    def __init__(self, cfg: Config) -> None:
        args = cfg.agent.get("args") or []
        if len(args) != 1:
            raise ValueError("agent backend scripted needs agent.args = [SCRIPT.json]")
        self.script = json.loads(Path(args[0]).read_text())

    def run(self, worktree: Path, payload: dict[str, Any], timeout: int) -> AgentRun:
        if isinstance(self.script, dict):
            steps = self.script.get(payload["idea"]["id"], [])
            k = payload["try"] - 1
            if k >= len(steps):
                return AgentRun(False, "script exhausted")
            return AgentRun(True, "", steps[k].get("reply", {}))
        k = payload["attempt"] - 1
        if k >= len(self.script):
            return AgentRun(True, "script exhausted", {"summary": "no change"})
        step = self.script[k]
        for path, content in step.get("write", {}).items():
            (worktree / path).parent.mkdir(parents=True, exist_ok=True)
            (worktree / path).write_text(content)
        for path in step.get("delete", []):
            (worktree / path).unlink()
        return AgentRun(True, "", step.get("reply", {"summary": f"script step {k}"}))


@register("scripted")
def _make(cfg: Config) -> Scripted:
    return Scripted(cfg)
