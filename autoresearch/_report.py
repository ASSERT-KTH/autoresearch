"""`ar report`: the search summary (results/search.json), ar/experiment.toml and REPORT.md.

Everything is generated from results files; every number of REPORT.md is a value of one of
them, printed with four significant digits and its sign, so that `osaudit numbers` traces it.
Each results file declares the instruments it depends on: a round's confirmation depends on its
two snapshot arms, not on the model as it is now, so it stays fresh as the search goes on.
`osaudit` must then be silent.
"""

from __future__ import annotations

import json
import math
import re
import shlex
import subprocess
from datetime import date
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from . import _git, _ledger, _run
from ._config import Config, load
from ._schema import url, validate
from ._study import EXPERIMENT, StudyError, _clean, alpha_of, decision, log_path, osaudit_toml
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


def _level(comparison: dict[str, Any], alpha: float) -> str:
    if comparison["diff_mean"] <= 0:
        return "none"
    return "strong" if comparison["p_value"] < alpha else "weak"


def _search_text(cfg: Config, s: dict[str, Any]) -> str:
    d = s["decisions"]
    return (
        "## Search (exploratory)\n\n"
        f"Exploratory: the search made {s['attempts']} attempts on `{cfg.explore}`: "
        f"{d['keep']} kept, {d['discard']} discarded, {d['rejected']} rejected, "
        f"{d['crash']} crashed and {d['timeout']} timed out. "
        f"On `{cfg.metric}` ({cfg.direction}), the first baseline scored {fmt(s['baseline'])} "
        f"and the best kept commit {fmt(s['best'])}. The noise floor of the first baseline is a "
        f"standard deviation of {fmt(s['noise_sd'])}, and an attempt was kept only if it beat the "
        f"best by more than its round's threshold. Every attempt is a table of `ar/ledger.toml`, "
        "and its commit stays under `refs/ar/attempts/`.\n")


def _confirm_text(k: int, c: dict[str, Any], verdict: str) -> str:
    cmp, arms = c["comparison"], c["arms"]
    return (
        f"\n## Round r{k} (confirmatory)\n\n"
        f"Pre-registered in `{c['provenance']['study']}` before the run, on `"
        f"{c['provenance']['inputs'][0]['path']}`, which no run had read. Over {cmp['n']} paired "
        f"seeds, the best commit of the round scored a mean of {fmt(arms['best']['mean'])} and "
        f"the round's baseline {fmt(arms['baseline']['mean'])}, a mean paired difference of "
        f"{fmt(cmp['diff_mean'])} for the best commit (one-sided exact sign-flip p = "
        f"{fmt(cmp['p_value'])}), against the level its registration fixed from the study's "
        f"false-discovery budget. Verdict: {verdict}.\n")


def _confirmations(root: Path) -> list[tuple[int, str, dict[str, Any]]]:
    out = []
    for p in (root / "results").glob("confirm-r*.json"):
        if m := re.fullmatch(r"confirm-r(\d+)\.json", p.name):
            out.append((int(m.group(1)), f"results/{p.name}", json.loads(p.read_text())))
    return sorted(out, key=lambda x: x[0])


def _depends(cfg: Config, root: Path, k: int, path: str, c: dict[str, Any]) -> dict[str, Any]:
    """A confirmation depends on the instrument, its two arms, and the frozen code."""
    commit = c["provenance"]["commit"]
    data = {cfg.explore, *(i["path"] for i in c["provenance"]["inputs"])}
    frozen = [p for p in _git.ls_files(root, commit)
              if any(fnmatch(p, g) for g in cfg.frozen)
              and p not in data and not fnmatch(p, cfg.holdout_glob)]
    arms = sorted(p.relative_to(root).as_posix()
                  for d in (f"arms/r{k}-best", f"arms/r{k}-baseline")
                  for p in (root / d).rglob("*") if p.is_file())
    return {"file": path, "instruments": [_run.COMPARE, *arms, *frozen]}


def report(root: Path) -> tuple[int, str]:
    """Write the report and audit the study; (osaudit's exit status, its output)."""
    cfg = load(root)
    lines = _ledger.read(root)
    _ledger.baseline(lines)
    _clean(root)
    log = log_path(root)
    out = _run.labelled(root, ["--explore", log], [_ledger.PATH], SEARCH_RESULTS,
                        ["python3", _run.SEARCH, _ledger.PATH], 300)
    if out.results is None:
        raise StudyError(f"search summary {out.status}: {out.reason}")
    search = out.results
    name = root.resolve().name
    confirmations = _confirmations(root)
    body = f"# Autoresearch: {name}\n\n" + _search_text(cfg, search)
    experiment: dict[str, Any] = {
        "schema": url("experiment-v1"), "id": EXPERIMENT,
        "title": f"Autoresearch on {name}"[:100],
        "question": f"Does each round of the search improve {cfg.metric} ({cfg.direction}) over "
                    "its baseline, on data no run had read?",
        "purpose": "confirmation" if confirmations else "open-question",
        "mode": "confirmatory" if confirmations else "exploratory",
        "status": "done", "started": lines[0]["at"][:10], "ended": date.today().isoformat(),
        "table": "none", "exploration_log": [log], "models": [name],
        "code": [_run.COMPARE, _run.SEARCH],
    }
    runs: list[dict[str, Any]] = [{"name": "search", "host": "local", "command": "ar loop",
                                   "code": [_run.COMPARE],
                                   "results": ["ar/attempts/", SEARCH_RESULTS]}]
    evidence: list[dict[str, Any]] = [{
        "claim": f"the search finds a commit better on {cfg.metric} than the baseline on "
                 f"{cfg.explore}",
        "strength": {name: "moderate" if search["decisions"]["keep"] else "none"},
        "basis": f"exploratory: first baseline {fmt(search['baseline'])}, best "
                 f"{fmt(search['best'])}",
        "findings": "../REPORT.md#search-exploratory"}]
    verdicts, depends = [], [{"file": SEARCH_RESULTS, "instruments": [_run.SEARCH]}]
    for k, path, c in confirmations:
        cmp, prov = c["comparison"], c["provenance"]
        alpha = alpha_of(root, prov["study"])
        verdict = decision(cmp, alpha)
        body += _confirm_text(k, c, verdict)
        runs.append({"name": f"confirm-r{k}", "host": "local",
                     "command": shlex.join(prov["command"]), "code": [_run.COMPARE],
                     "results": [path]})
        evidence.append({
            "claim": f"round {k}'s best commit beats its baseline on {cfg.metric} on "
                     f"{prov['inputs'][0]['path']}",
            "strength": {name: _level(cmp, alpha)},
            "basis": f"{cmp['n']} paired seeds, mean difference {fmt(cmp['diff_mean'])}, "
                     f"p {fmt(cmp['p_value'])}, alpha {fmt(alpha)}",
            "findings": f"../REPORT.md#round-r{k}-confirmatory"})
        verdicts.append({"name": f"H{k}", "decision": verdict, "results": path})
        depends.append(_depends(cfg, root, k, path, c))
    if confirmations:
        experiment["prereg"] = [c["provenance"]["study"] for _, _, c in confirmations]
        experiment["verdict"] = verdicts
    experiment["runs"], experiment["evidence"] = runs, evidence
    if problems := validate(experiment, "experiment-v1"):
        raise StudyError("experiment-v1: " + "; ".join(problems))
    (root / "ar" / "experiment.toml").write_text(dumps(experiment))
    (root / "REPORT.md").write_text(front_matter({"schema": url("document-v1")}, body))
    (root / "osaudit.toml").write_text(osaudit_toml(cfg, depends))
    _git.commit_all(root, "ar: report")
    r = subprocess.run([*_run.osaudit()], cwd=root, capture_output=True, text=True, check=False)
    return r.returncode, (r.stdout + r.stderr).strip()
