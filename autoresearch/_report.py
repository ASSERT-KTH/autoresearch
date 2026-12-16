"""`ar report`: the search summary (results/search.json), ar/experiment.toml and REPORT.md.

Everything is generated from results files; every number of REPORT.md is a value of one of
them, printed with four significant digits, so that `osaudit numbers` traces it. The report
ends the study: `osaudit` must then be silent.
"""

from __future__ import annotations

import json
import math
import shlex
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

from . import _git, _ledger, _run
from ._config import load
from ._schema import url, validate
from ._study import (
    CONFIRM_RESULTS,
    EXPERIMENT,
    StudyError,
    _clean,
    decision,
    log_path,
    osaudit_toml,
)
from ._toml import dumps, front_matter

SEARCH_RESULTS = "results/search.json"


def fmt(v: float | int) -> str:
    """Four significant digits, fixed point (osaudit matches within half a unit of the last)."""
    if isinstance(v, int) or float(v).is_integer() and abs(v) >= 1:
        return str(int(v))
    if v == 0:
        return "0"
    decimals = max(0, 3 - math.floor(math.log10(abs(v))))
    return f"{v:.{decimals}f}"


class Printer:
    """Prints values; a negative one also gets a [[numbers.derive]] entry, `0 - <value name>`.

    osaudit reads printed numbers without their sign, so `-0.19` would match a value 0.19; the
    derivation ties the printed digits to the value they are the magnitude of.
    """

    def __init__(self) -> None:
        self.derive: list[dict[str, str]] = []

    def __call__(self, v: float | int, name: str) -> str:
        if v >= 0:
            return fmt(v)
        text = fmt(-v)
        entry = {"value": text, "expr": f"0 - {name}"}
        if entry not in self.derive:
            self.derive.append(entry)
        return f"-{text}"


def _level(comparison: dict[str, Any], alpha: float) -> str:
    if comparison["diff_mean"] <= 0:
        return "none"
    return "strong" if comparison["p_value"] < alpha else "weak"


def _search_text(cfg: Any, s: dict[str, Any], p: Printer) -> str:
    d = s["decisions"]
    return (
        "## Search (exploratory)\n\n"
        f"Exploratory: the search made {s['attempts']} attempts on `{cfg.explore}`: "
        f"{d['keep']} kept, {d['discard']} discarded, {d['rejected']} rejected, "
        f"{d['crash']} crashed and {d['timeout']} timed out. "
        f"On `{cfg.metric}` ({cfg.direction}), the baseline scored "
        f"{p(s['baseline'], 'search.baseline')} and the best kept commit "
        f"{p(s['best'], 'search.best')}. The noise floor of the baseline is a standard "
        f"deviation of "
        f"{fmt(s['noise_sd'])}, and an attempt was kept only if it beat the best by "
        f"more than {fmt(s['threshold'])}. Every attempt is a table of `ar/ledger.toml`, and its "
        "commit stays under `refs/ar/attempts/`.\n")


def _confirm_text(c: dict[str, Any], prereg: str, verdict: str, best: str, base: str,
                  p: Printer) -> str:
    cmp, arms = c["comparison"], c["arms"]
    return (
        "\n## Confirmation (confirmatory)\n\n"
        f"Pre-registered in `{prereg}` before the run, on data the search never read. "
        f"Over {cmp['n']} paired seeds, the best commit `{best[:12]}` scored a mean of "
        f"{p(arms['head']['mean'], 'confirm.arms.head.mean')} and the baseline `{base[:12]}` "
        f"{p(arms['baseline']['mean'], 'confirm.arms.baseline.mean')}, a mean paired difference "
        f"of {p(cmp['diff_mean'], 'confirm.comparison.diff_mean')} for the best commit "
        f"(one-sided exact sign-flip p = {fmt(cmp['p_value'])}). Verdict: {verdict}.\n")


def report(root: Path) -> tuple[int, str]:
    """Write the report and audit the study; (osaudit's exit status, its output)."""
    cfg = load(root)
    lines = _ledger.read(root)
    origin = _ledger.baseline(lines)["base"]
    _clean(root)
    log = log_path(root)
    out = _run.labelled(root, ["--explore", log], [_ledger.PATH], SEARCH_RESULTS,
                        ["python3", _run.SEARCH, _ledger.PATH], 300)
    if out.results is None:
        raise StudyError(f"search summary {out.status}: {out.reason}")
    search = out.results
    name = root.resolve().name
    confirmed = (root / CONFIRM_RESULTS).exists()
    printer = Printer()
    body = f"# Autoresearch: {name}\n\n" + _search_text(cfg, search, printer)
    experiment: dict[str, Any] = {
        "schema": url("experiment-v1"), "id": EXPERIMENT,
        "title": f"Autoresearch on {name}"[:100],
        "question": f"Does the search improve {cfg.metric} ({cfg.direction}) over the "
                    "baseline, on data it never read?",
        "purpose": "confirmation" if confirmed else "open-question",
        "mode": "confirmatory" if confirmed else "exploratory",
        "status": "done", "started": lines[0]["at"][:10], "ended": date.today().isoformat(),
        "table": "none", "exploration_log": [log], "models": [name],
        "code": [_run.COMPARE, _run.SEARCH],
    }
    runs = [{"name": "search", "host": "local", "command": "ar loop", "code": [_run.COMPARE],
             "results": ["ar/attempts/", SEARCH_RESULTS]}]
    evidence = [{
        "claim": f"the search finds a commit better on {cfg.metric} than the baseline on "
                 f"{cfg.explore}",
        "strength": {name: "moderate" if search["decisions"]["keep"] else "none"},
        "basis": f"exploratory: baseline {fmt(search['baseline'])}, best "
                 f"{fmt(search['best'])}, threshold {fmt(search['threshold'])}",
        "findings": "../REPORT.md#search-exploratory"}]
    if confirmed:
        c = json.loads((root / CONFIRM_RESULTS).read_text())
        prov = c["provenance"]
        verdict = decision(c["comparison"], cfg.alpha)
        body += _confirm_text(c, prov["study"], verdict, prov["commit"], origin, printer)
        experiment["prereg"] = [prov["study"]]
        runs.append({"name": "confirm", "host": "local", "command": shlex.join(prov["command"]),
                     "code": [_run.COMPARE], "results": [CONFIRM_RESULTS]})
        cmp = c["comparison"]
        evidence.append({
            "claim": f"the best commit beats the baseline on {cfg.metric} on {cfg.confirm}",
            "strength": {name: _level(cmp, cfg.alpha)},
            "basis": f"{cmp['n']} paired seeds, mean difference {fmt(cmp['diff_mean'])}, "
                     f"p {fmt(cmp['p_value'])}, alpha {cfg.alpha}",
            "findings": "../REPORT.md#confirmation-confirmatory"})
        experiment["verdict"] = [{"name": "H1", "decision": verdict,
                                  "results": CONFIRM_RESULTS}]
    experiment["runs"], experiment["evidence"] = runs, evidence
    if problems := validate(experiment, "experiment-v1"):
        raise StudyError("experiment-v1: " + "; ".join(problems))
    (root / "ar" / "experiment.toml").write_text(dumps(experiment))
    (root / "REPORT.md").write_text(front_matter({"schema": url("document-v1")}, body))
    (root / "osaudit.toml").write_text(osaudit_toml(cfg, True, printer.derive))
    _git.commit_all(root, "ar: report")
    r = subprocess.run([*_run.osaudit()], cwd=root, capture_output=True, text=True, check=False)
    return r.returncode, (r.stdout + r.stderr).strip()
