"""The `ar` command line: the documented verification sequence, exit codes, silence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from autoresearch._cli import main

from .conftest import Make


def ar(capsys: pytest.CaptureFixture[str], root: Path, *args: str) -> tuple[int, str, str]:
    with pytest.raises(SystemExit) as e:
        main(["--root", str(root), *args])
    out = capsys.readouterr()
    return int(e.value.code or 0), out.out, out.err


def test_cli_full_sequence(make_study: Make, script3: list[dict[str, Any]],
                           capsys: pytest.CaptureFixture[str]) -> None:
    root = make_study(script3)
    assert ar(capsys, root, "init") == (0, "", "")
    assert ar(capsys, root, "init") == (0, "", "")  # no-op, silent
    code, out, _ = ar(capsys, root, "loop", "--iterations", "3")
    assert code == 0 and out.splitlines()[0].startswith("attempt 1: keep")
    code, out, _ = ar(capsys, root, "--json", "confirm")
    assert code == 0 and json.loads(out)["decision"] == "GO"
    assert ar(capsys, root, "report") == (0, "", "")
    assert (root / "ar" / "ledger.toml").read_text().count("[[attempts]]") == 4


def test_cli_exit_codes(make_study: Make, capsys: pytest.CaptureFixture[str],
                        tmp_path: Path) -> None:
    code, _, err = ar(capsys, tmp_path, "step")
    assert code == 2 and "autoresearch.toml" in err
    root = make_study([])
    ar(capsys, root, "init")
    code, out, _ = ar(capsys, root, "--json", "step")
    assert code == 0 and json.loads(out)["decision"] == "rejected"
    code, _, err = ar(capsys, root, "confirm")
    assert code == 1 and "nothing to confirm" in err
