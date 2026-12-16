"""The instrument template: its statistic on known cases, and its runs."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

TEMPLATE = Path(__file__).resolve().parent.parent / "autoresearch" / "templates" / "ar_compare.py"


def module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ar_compare", TEMPLATE)
    assert spec and spec.loader
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_sign_flip_all_positive_is_minimal() -> None:
    assert module().sign_flip_p([1.0] * 10) == 1 / 1024


def test_sign_flip_symmetric_is_large() -> None:
    assert module().sign_flip_p([1.0, -1.0, 1.0, -1.0]) > 0.5


def test_sign_flip_zero_differences_is_one() -> None:
    assert module().sign_flip_p([0.0, 0.0, 0.0]) == 1.0


def test_compare_runs_two_arms(tmp_path: Path) -> None:
    (tmp_path / "m.py").write_text("K = 2\n")
    (tmp_path / "arm" ).mkdir()
    (tmp_path / "arm" / "m.py").write_text("K = 1\n")
    (tmp_path / "d.txt").write_text("x")
    (tmp_path / "e.py").write_text(
        "import json, sys\nsys.path.insert(0, '.')\nimport m\n"
        "print(json.dumps({'s': m.K + int(sys.argv[1]) / 100}))\n")
    r = subprocess.run([sys.executable, str(TEMPLATE), "--data", "d.txt", "--seeds", "5",
                        "--metric", "s", "--direction", "max", "--arm", "base=arm", "--",
                        sys.executable, "e.py", "{seed}"], cwd=tmp_path, capture_output=True,
                       text=True, check=True)
    out = json.loads(r.stdout)
    assert out["arms"]["head"]["mean"] == 2.02 and out["arms"]["base"]["mean"] == 1.02
    assert out["comparison"]["diff_mean"] == 1.0 and out["comparison"]["p_value"] == 1 / 32


def test_compare_fails_on_missing_metric(tmp_path: Path) -> None:
    (tmp_path / "d.txt").write_text("x")
    r = subprocess.run([sys.executable, str(TEMPLATE), "--data", "d.txt", "--seeds", "2",
                        "--metric", "s", "--direction", "min", "--", sys.executable, "-c",
                        "print('{}')"], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert r.returncode != 0 and "'s'" in r.stderr
