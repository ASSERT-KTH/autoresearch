"""`ideas/<id>.toml` (idea-v1) and `ideas/queue.toml` (idea-queue-v1): what to try next.

An agent proposes ideas in its reply; each is validated and written here, appended to the
queue. The loop takes the head of the queue for its next attempt and marks it started.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from ._schema import url, validate
from ._toml import dumps

QUEUE = "ideas/queue.toml"
PURPOSES = ("open-question", "explanation", "external-validity")  # what a proposal may set


def queue(root: Path) -> list[str]:
    p = root / QUEUE
    return list(tomllib.loads(p.read_text())["order"]) if p.exists() else []


def write_queue(root: Path, order: list[str]) -> None:
    (root / QUEUE).parent.mkdir(exist_ok=True)
    (root / QUEUE).write_text(dumps({"schema": url("idea-queue-v1"), "order": order}))


def load(root: Path, idea: str) -> dict[str, Any]:
    return tomllib.loads((root / "ideas" / f"{idea}.toml").read_text())


def slug(title: str, taken: set[str]) -> str:
    base = "-".join(re.findall(r"[a-z0-9]+", title.lower()))[:40].strip("-") or "idea"
    s, k = base, 2
    while s in taken:
        s, k = f"{base}-{k}", k + 1
    return s


def add(root: Path, proposed: list[Any], origin: str) -> tuple[list[str], list[str]]:
    """Write the valid proposed ideas, queue them; return (ids written, problems)."""
    taken = {p.stem for p in (root / "ideas").glob("*.toml")}
    written, problems = [], []
    for i, p in enumerate(proposed):
        if not isinstance(p, dict):
            problems.append(f"idea {i}: not an object")
            continue
        ident = slug(str(p.get("title", "")), taken)
        doc: dict[str, Any] = {"schema": url("idea-v1"), "id": ident,
               "title": p.get("title"), "question": p.get("question"),
               "purpose": p.get("purpose") if p.get("purpose") in PURPOSES else "open-question",
               "status": "open",
               "added": date.today().isoformat(), "origin": [origin]}
        if isinstance(p.get("claim"), str):
            doc["claim"] = p["claim"]
        if doc["purpose"] == "explanation":
            doc["explains"] = p.get("explains")
        errs = validate(doc, "idea-v1")
        if errs:
            problems.append(f"idea {i}: " + "; ".join(errs))
            continue
        taken.add(ident)
        (root / "ideas").mkdir(exist_ok=True)
        (root / "ideas" / f"{ident}.toml").write_text(dumps(doc))
        written.append(ident)
    write_queue(root, queue(root) + written)
    return written, problems


def first(root: Path, ok: Callable[[dict[str, Any]], bool]) -> str | None:
    """The first queued idea that `ok` accepts (launchable), or None."""
    return next((i for i in queue(root) if ok(load(root, i))), None)


def start(root: Path, idea: str, experiment: str, note: str) -> None:
    doc = load(root, idea)
    doc.update(status="started", experiment=experiment, notes=note)
    (root / "ideas" / f"{idea}.toml").write_text(dumps(doc))
    write_queue(root, [i for i in queue(root) if i != idea])
