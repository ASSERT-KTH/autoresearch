"""The JSON Schemas of the conventions (assert-research-agent/schemas), vendored, and validation.

Every structured file `ar` reads or writes names its schema URL in a `schema` key; `validate`
checks a document against the schema that URL names and returns the problems, [] when valid.
"""

from __future__ import annotations

import json
from functools import cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator

BASE = "https://github.com/ASSERT-KTH/assert-research-agent/blob/main/schemas/"
NAMES = ("autoresearch-v1", "ledger-v1", "audit-v1", "document-v1", "exploration-log-v1",
         "prereg-v1", "provenance-v1", "idea-v1", "idea-queue-v1", "experiment-v2", "claim-v1")


def url(name: str) -> str:
    return f"{BASE}{name}.json"


@cache
def _validator(name: str) -> Draft202012Validator:
    doc = json.loads(files("autoresearch").joinpath("schemas", f"{name}.json").read_text())
    return Draft202012Validator(doc)


def validate(doc: Any, name: str) -> list[str]:
    """Why `doc` is not valid against schema `name`; [] when it is."""
    if name not in NAMES:
        raise KeyError(name)
    out = []
    for e in sorted(_validator(name).iter_errors(doc), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in e.absolute_path) or "(root)"
        out.append(f"{where}: {e.message}")
    return out
