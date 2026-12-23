"""`ar report`: the search summary (results/search.json), ar/experiment.toml and REPORT.md.

Every path in ar/experiment.toml (code, results, exploration log, pre-registrations, findings)
is relative to the study's root, never to ar/.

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
import tomllib
from datetime import date
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from . import _claims, _git, _ledger, _run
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
        f"and its commit stays under `{cfg.attempts_ref}/`.\n")


def _confirm_text(k: int, c: dict[str, Any], verdict: str, breached: list[str]) -> str:
    cmp, arms = c["comparison"], c["arms"]
    return (
        f"\n## Round r{k} (confirmatory)\n\n"
        f"Pre-registered in `{c['provenance']['study']}` before the run, on `"
        f"{c['provenance']['inputs'][0]['path']}`, which no run had read. Over {cmp['n']} paired "
        f"seeds, the best commit of the round scored a mean of {fmt(arms['best']['mean'])} and "
        f"the round's baseline {fmt(arms['baseline']['mean'])}, a mean paired difference of "
        f"{fmt(cmp['diff_mean'])} for the best commit (one-sided exact sign-flip p = "
        f"{fmt(cmp['p_value'])}), against the level its registration fixed from the study's "
        f"false-discovery budget. Verdict: {verdict}"
        + (f", whatever the difference: on this data the best commit moved control "
           f"{', '.join(breached)} out of its band" if breached else "") + ".\n")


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


def _claim_depends(cfg: Config, root: Path, rel: str, ident: str,
                   r: dict[str, Any]) -> dict[str, Any]:
    """A claim's results depend on the instrument, the claim file and the frozen code."""
    commit = r["provenance"]["commit"]
    frozen = [p for p in _git.ls_files(root, commit) if any(fnmatch(p, g) for g in cfg.frozen)
              and not fnmatch(p, cfg.holdout_glob) and p != cfg.explore]
    code = _claims.code_of(tomllib.loads((root / _claims.path(ident)).read_text()))
    return {"file": rel, "instruments": [_claims.INSTRUMENT, _claims.path(ident), *code,
                                         *frozen]}


def _prediction_text(claim: dict[str, Any], r: dict[str, Any]) -> str:
    rows = "; ".join(f"`{b['baseline']}` {fmt(b['mean'])} (p = {fmt(b['p'])})"
                     for b in r["baselines"])
    return (f"\n## Claim {claim['id']} (confirmatory)\n\n"
            f"Prediction, registered in `{r['provenance']['study']}` before its held-out items "
            f"were drawn: `{claim['statement']}` Accuracy of `{r['predictor']['name']}` "
            f"{fmt(r['predictor']['mean'])}; baselines: {rows}. Verdict: {r['verdict']}.\n")


def _phenomena_text(root: Path) -> str:
    out = ""
    for p in sorted((root / _claims.DIR).glob("phenomenon-r*.toml")):
        c = tomllib.loads(p.read_text())
        kids = ", ".join(f"`ideas/{i}.toml`" for i in c["phenomenon"]["children"]) or "none"
        out += (f"\n## Phenomenon {c['id']} (exploratory)\n\n"
                f"The effect confirmed in `{c['phenomenon']['results']}`, as the reader names "
                f"it: `{c['statement']}` It explains nothing by itself; its child ideas, each "
                f"checked for novelty before it is tried: {kids}.\n")
    return out


def _rechecks(root: Path) -> list[tuple[str, dict[str, Any]]]:
    return [(f"results/{p.name}", json.loads(p.read_text()))
            for p in sorted((root / "results").glob("recheck-*.json"))]


def _law_text(claim: dict[str, Any], r: dict[str, Any]) -> str:
    rows = "; ".join(f"`{h['name']}`: {fmt(h['mean'])} (registered interval {fmt(h['low'])} to "
                     f"{fmt(h['high'])})" for h in r["heldout"])
    alts = ", ".join(f"`{a['name']}` (squared error {fmt(a['mse'])})"
                     for a in r["better_alternatives"])
    return (f"\n## Claim {claim['id']} (confirmatory)\n\n"
            f"Law, registered in `{r['provenance']['study']}` with its prediction intervals "
            f"fixed by a fit on the fit points only: `{claim['statement']}` At the held-out "
            f"points, measured after the registration: {rows}. Squared error of the form "
            f"{fmt(r['mse'])}" + (f"; alternatives that predict better: {alts}" if alts else
                                  "; no alternative predicts better")
            + f". Verdict: {r['verdict']}.\n")


def _contradiction_text(claim: dict[str, Any], r: dict[str, Any]) -> str:
    c, pos, att = claim["contradiction"], r["paper_setting"], r["attacked_setting"]
    return (f"\n## Claim {claim['id']} (confirmatory)\n\n"
            f"Contradiction of `{c['paper']['ref']}` (`{c['paper']['location']}`, quote "
            "verified in "
            f"its full text), registered in `{r['provenance']['study']}`: "
            f"`{claim['statement']}` Positive control in `{c['paper_setting']}`: mean effect "
            f"{fmt(pos['mean'])} (p = {fmt(pos['p'])}). Attacked setting "
            f"`{c['attacked_setting']}`: mean effect "
            f"{fmt(att['mean'])}; p of the paper's sign {fmt(r['p_supports'])}, of "
            f"equivalence within the margin {fmt(r['p_equivalence'])}, of the opposite sign "
            f"{fmt(r['p_opposite'])}; power at the paper's effect {fmt(r['power'])}. "
            f"Verdict: {r['verdict']}.\n")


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
        "schema": url("experiment-v2"), "id": EXPERIMENT,
        "title": f"Autoresearch on {name}"[:100],
        "question": f"Does each round of the search improve {cfg.metric} ({cfg.direction}) over "
                    "its baseline, on data no run had read?",
        "purpose": "confirmation" if confirmations else "open-question",
        "mode": "confirmatory" if confirmations else "exploratory",
        "status": "done", "started": lines[0]["at"][:10], "ended": date.today().isoformat(),
        "table": "none", "exploration_log": [log], "models": [name],
        "code": [_run.COMPARE, _run.SEARCH],
    }
    here = cfg.remote["host"] if cfg.remote else "local"
    runs: list[dict[str, Any]] = [{"name": "search", "host": here, "command": "ar loop",
                                   "code": [_run.COMPARE],
                                   "results": ["ar/attempts/", SEARCH_RESULTS]}]
    evidence: list[dict[str, Any]] = [{
        "claim": f"the search finds a commit better on {cfg.metric} than the baseline on "
                 f"{cfg.explore}",
        "strength": {name: "moderate" if search["decisions"]["keep"] else "none"},
        "basis": f"exploratory: first baseline {fmt(search['baseline'])}, best "
                 f"{fmt(search['best'])}",
        "findings": "REPORT.md#search-exploratory"}]
    verdicts, depends = [], [{"file": SEARCH_RESULTS, "instruments": [_run.SEARCH]}]
    for k, path, c in confirmations:
        cmp, prov = c["comparison"], c["provenance"]
        alpha = alpha_of(root, prov["study"])
        breached = list(_run.out_of_band(cfg, c.get("arms", {}).get("best", {})))
        verdict = decision(cmp, alpha, breached)
        body += _confirm_text(k, c, verdict, breached)
        host = c.get("arms", {}).get("best", {}).get("remote", {}).get("host", "local")
        runs.append({"name": f"confirm-r{k}", "host": host,
                     "command": shlex.join(prov["command"]), "code": [_run.COMPARE],
                     "results": [path]})
        evidence.append({
            "claim": f"round {k}'s best commit beats its baseline on {cfg.metric} on "
                     f"{prov['inputs'][0]['path']}",
            "strength": {name: _level(cmp, alpha)},
            "basis": f"{cmp['n']} paired seeds, mean difference {fmt(cmp['diff_mean'])}, "
                     f"p {fmt(cmp['p_value'])}, alpha {fmt(alpha)}",
            "findings": f"REPORT.md#round-r{k}-confirmatory"})
        verdicts.append({"name": f"H{k}", "decision": verdict, "results": path})
        depends.append(_depends(cfg, root, k, path, c))
    claims = _claims.judged(root)
    for claim, res in claims:
        ident, rel = claim["id"], _claims.results(claim["id"])
        kind, verdict = claim["kind"], res["verdict"]
        text = {"law": _law_text, "contradiction": _contradiction_text,
                "prediction": _prediction_text}[kind]
        body += text(claim, res)
        runs.append({"name": f"claim-{ident}", "host": "local",
                     "command": shlex.join(res["provenance"]["command"]),
                     "code": [_claims.INSTRUMENT, *_claims.code_of(claim)], "results": [rel]})
        evidence.append({
            "claim": claim["statement"],
            "strength": {name: "strong" if verdict in _claims.GO[kind] else "none"},
            "basis": f"{kind}, registered in {res['provenance']['study']}: {verdict}",
            "findings": f"REPORT.md#claim-{ident}-confirmatory"})
        verdicts.append({"name": f"C-{ident}",
                         "decision": "GO" if verdict in _claims.GO[kind] else "STOP",
                         "results": rel})
        depends.append(_claim_depends(cfg, root, rel, ident, res))
        fit_rel = _claims.fit_results(ident)
        if (root / fit_rel).exists():
            fr = json.loads((root / fit_rel).read_text())
            depends.append(_claim_depends(cfg, root, fit_rel, ident, fr))
    rechecks = _rechecks(root)
    if rechecks:
        body += ("\n## Rechecks (exploratory)\n\nEach judged claim's test rerun with other "
                 "parameters, on seeds of its own: "
                 + "; ".join(f"`{x['claim']}` under `{shlex.join(x['provenance']['command'][3:])}`"
                             f": {x['verdict']}" for _, x in rechecks) + ".\n")
    for rel, rr in rechecks:
        depends.append(_claim_depends(cfg, root, rel, rr["claim"], rr))
    body += _phenomena_text(root)
    preregs = [c["provenance"]["study"] for _, _, c in confirmations] + [
        res["provenance"]["study"] for _, res in claims]
    if preregs:
        experiment["purpose"], experiment["mode"] = "confirmation", "confirmatory"
        experiment["prereg"] = preregs
        experiment["verdict"] = verdicts
    experiment["runs"], experiment["evidence"] = runs, evidence
    if problems := validate(experiment, "experiment-v2"):
        raise StudyError("experiment-v2: " + "; ".join(problems))
    (root / "ar" / "experiment.toml").write_text(dumps(experiment))
    (root / "REPORT.md").write_text(front_matter({"schema": url("document-v1")}, body))
    (root / "osaudit.toml").write_text(osaudit_toml(cfg, depends))
    _git.commit_all(root, "ar: report")
    r = subprocess.run([*_run.osaudit()], cwd=root, capture_output=True, text=True, check=False)
    return r.returncode, (r.stdout + r.stderr).strip()
