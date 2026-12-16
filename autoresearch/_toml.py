"""A TOML writer for the documents `ar` writes: scalars, lists, inline tables, arrays of tables."""

from __future__ import annotations

import json
from typing import Any


def value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)  # a JSON string is a TOML basic string
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{key(k)} = {value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"no TOML for {type(v).__name__}")


def key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() else json.dumps(k)


def dumps(doc: dict[str, Any]) -> str:
    """Top-level keys first, then each list of tables as [[name]] blocks."""
    def tables(v: Any) -> bool:
        return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)

    out = [f"{key(k)} = {value(v)}\n" for k, v in doc.items() if not tables(v)]
    for k, v in doc.items():
        if tables(v):
            for item in v:
                out.append(f"\n[[{key(k)}]]\n")
                out += [f"{key(ik)} = {value(iv)}\n" for ik, iv in item.items()]
    return "".join(out)


def front_matter(doc: dict[str, Any], body: str) -> str:
    """A Markdown file with TOML front matter between +++ lines (the conventions' format)."""
    return f"+++\n{dumps(doc)}+++\n{body}"
