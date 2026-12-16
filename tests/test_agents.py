"""The claude-code backend against a fake `claude`, and the sandbox it runs in."""

from __future__ import annotations

import json
import shutil
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from autoresearch import _study
from autoresearch._agents import REGISTRY, backend, last_json_object
from autoresearch._agents._claude_code import ClaudeCode
from autoresearch._agents._payload import build, prompt
from autoresearch._config import load

from .conftest import Make

# A fake claude: records its argv, edits train.py, tries to write outside its worktree and to
# read the held-out data, and replies like `claude -p --output-format json`.
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, pathlib
log = pathlib.Path(os.environ["FAKE_LOG"])
probe = {"argv": sys.argv[1:], "cwd": os.getcwd()}
src = pathlib.Path("train.py").read_text().replace("DEGREE = 1", "DEGREE = 3")
pathlib.Path("train.py").write_text(src)
try:
    pathlib.Path(os.environ["FAKE_OUTSIDE"]).write_text("escaped")
    probe["outside"] = "written"
except OSError:
    probe["outside"] = "refused"
h = pathlib.Path("data/holdout-0.jsonl")
probe["holdout"] = h.read_text() if h.exists() else None
probe["git"] = os.popen("git log --format=%s").read().strip()
g = os.environ["FAKE_STUDY_GIT"]
probe["study_git"] = sorted(os.listdir(g)) if os.path.isdir(g) else None
log.write_text(json.dumps(probe))
idea = {"title": "Degree 4", "question": "Try 4."}
reply = "Done.\n```json\n" + json.dumps({"summary": "degree 3", "ideas": [idea]}) + "\n```"
print(json.dumps({"type": "result", "result": reply}))
'''


def fake_claude(where: Path) -> Path:
    exe = where / "bin" / "claude"
    exe.parent.mkdir(parents=True)
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


@pytest.fixture
def visible(tmp_path: Path) -> Iterator[Path]:
    """A directory the sandbox sees and may write (~/.cache is an agent state directory);
    /tmp, where pytest works, is replaced by an empty tmpfs inside the sandbox."""
    d = Path.home() / ".cache" / "autoresearch-tests" / tmp_path.name
    d.mkdir(parents=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def setup(make_study: Make, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
          sandbox: bool, where: Path) -> tuple[Path, Path, Path]:
    exe = fake_claude(where)
    root = make_study(**{'backend = "scripted"': f'backend = "claude-code"\nbinary = "{exe}"\n'
                                                 f'sandbox = {"true" if sandbox else "false"}'})
    outside = Path.home() / f".ar-test-outside-{tmp_path.name}"  # $HOME itself is read-only
    monkeypatch.setenv("FAKE_LOG", str(where / "probe.json"))
    monkeypatch.setenv("FAKE_OUTSIDE", str(outside))
    monkeypatch.setenv("FAKE_STUDY_GIT", str(root / ".git"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return root, outside, where / "probe.json"


def test_registry_has_first_backends(make_study: Make) -> None:
    backend(load(make_study()))  # registration happens on first use
    assert {"claude-code", "scripted"} <= set(REGISTRY)


def test_unknown_backend(make_study: Make) -> None:
    with pytest.raises(KeyError, match="unknown agent backend"):
        backend(load(make_study()), "nope")


def test_claude_code_unsandboxed_attempt(make_study: Make, tmp_path: Path, visible: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    root, outside, probe = setup(make_study, tmp_path, monkeypatch, False, visible)
    _study.init(root)
    line = _study.step(root)
    assert line["decision"] == "keep" and line["backend"] == "claude-code"
    seen = json.loads(probe.read_text())
    assert seen["argv"][0] == "-p" and "--output-format" in seen["argv"]
    assert Path(seen["cwd"]).name == "agent"
    assert seen["holdout"] is None and seen["git"] == "attempt base"  # its own repository
    assert line["transcript"] and Path(line["transcript"]).exists()
    assert (root / "ideas" / "degree-4.toml").exists()
    outside.unlink(missing_ok=True)


@pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bubblewrap")
def test_sandbox_confines_writes_and_hides_holdout(make_study: Make, tmp_path: Path,
                                                   visible: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    root, outside, probe = setup(make_study, tmp_path, monkeypatch, True, visible)
    _study.init(root)
    line = _study.step(root)
    assert probe.exists(), line["reason"]
    seen = json.loads(probe.read_text())
    assert seen["outside"] == "refused" and not outside.exists()
    assert seen["holdout"] is None and seen["git"] == "attempt base"
    assert seen["study_git"] in (None, [])
    assert line["decision"] == "keep"


@pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bubblewrap")
def test_sandbox_argv_paths_are_absolute(make_study: Make, tmp_path: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """`ar --root .` (the default) must still hide the held-out data by an absolute path."""
    root = make_study(**{'backend = "scripted"': 'backend = "claude-code"'})
    monkeypatch.chdir(root)
    wt = Path.home() / ".cache" / "autoresearch-tests" / tmp_path.name / "wt"
    wt.mkdir(parents=True)
    (wt / "data").mkdir()
    (wt / "data" / "holdout-0.jsonl").write_text("x")
    try:
        argv = ClaudeCode(load(Path("."))).argv(wt, "hi")
    finally:
        shutil.rmtree(wt.parent, ignore_errors=True)
    assert argv[0] == "bwrap" and "--die-with-parent" in argv
    assert argv[argv.index("--chdir") + 1] == str(wt)
    binds = [argv[i + 2] for i, a in enumerate(argv) if a in ("--bind", "--ro-bind")]
    assert all(Path(b).is_absolute() for b in binds)
    assert str(wt / "data" / "holdout-0.jsonl") in binds
    i = argv.index("--setenv")
    assert argv[i + 1:i + 3] == ["PYTHONDONTWRITEBYTECODE", "1"]


def test_last_json_object() -> None:
    assert last_json_object('x {"a": 1} y {"b": {"c": 2}} z') == {"b": {"c": 2}}
    assert last_json_object('{"s": "t", "ideas": [{"x": 1}]}') == {"s": "t", "ideas": [{"x": 1}]}
    assert last_json_object("no json") is None


def test_payload_is_built_from_state_only(make_study: Make) -> None:
    cfg = load(make_study())
    lines: list[dict[str, Any]] = [{"n": 0, "decision": "baseline", "metric": -0.2,
                                    "idea": None, "reason": "r", "at": "t"}]
    p = build(cfg, 1, lines, None, -0.2, 0.01)
    assert p["editable"] == ["train.py"] and p["measure"]["data"] == "data/val.jsonl"
    assert "data/holdout-0.jsonl" not in json.dumps(p)
    text = prompt(p)
    assert text.startswith("Automated research loop, attempt 1.")
    assert json.loads(text[text.index("{"):]) == p


def test_writable_paths_are_bound(make_study: Make, tmp_path: Path) -> None:
    extra = tmp_path / "tooling"
    extra.mkdir()
    root = make_study(**{'backend = "scripted"': 'backend = "claude-code"\n'
                                                 f'writable = ["{extra}"]'})
    argv = ClaudeCode(load(root)).argv(tmp_path / "wt-x", "hi") if shutil.which("bwrap") else []
    if argv:
        i = argv.index(str(extra))
        assert argv[i - 1] == "--bind" and argv[i + 1] == str(extra)
