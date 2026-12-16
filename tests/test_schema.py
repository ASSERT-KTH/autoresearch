from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from autoresearch._schema import NAMES, url, validate

TOY = Path(__file__).resolve().parent.parent / "autoresearch" / "examples" / "toy"
UPSTREAM = Path(__file__).resolve().parents[2] / "assert-research-agent" / "schemas"


def toy() -> dict[str, object]:
    return tomllib.loads((TOY / "autoresearch.toml").read_text())


def test_toy_config_is_valid() -> None:
    assert validate(toy(), "autoresearch-v1") == []


def test_missing_metric_is_invalid() -> None:
    doc = toy()
    del doc["objective"]["metric"]  # type: ignore[attr-defined]
    assert any("metric" in p for p in validate(doc, "autoresearch-v1"))


def test_unknown_key_is_invalid() -> None:
    doc = toy()
    doc["objective"]["metrics"] = "typo"  # type: ignore[index]
    assert validate(doc, "autoresearch-v1") != []


def test_every_vendored_schema_names_its_url() -> None:
    root = Path(__file__).resolve().parent.parent / "autoresearch" / "schemas"
    for name in NAMES:
        assert json.loads((root / f"{name}.json").read_text())["$id"] == url(name)


@pytest.mark.skipif(not UPSTREAM.is_dir(), reason="no assert-research-agent checkout beside")
def test_vendored_schemas_equal_upstream() -> None:
    root = Path(__file__).resolve().parent.parent / "autoresearch" / "schemas"
    for name in NAMES:
        up = UPSTREAM / f"{name}.json"
        if up.exists():
            assert json.loads(up.read_text()) == json.loads((root / f"{name}.json").read_text())
