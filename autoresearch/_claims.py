"""`ar claim ID`: test a registered claim (claims/<id>.toml, claim-v1) that the data could refute.

A claim file is its registration: committed before the test, never edited after (`ar` refuses
an uncommitted or modified one, and the pre-registration records its path among its data).

- law: `ar` runs the fit points (an exploratory osaudit run, results/claim-<id>-fit.json) and
  refuses to register a law whose prediction intervals at the held-out points are wider than
  `max_width`: such a law could not be refuted. It then pre-registers the test, with the
  intervals fixed in the fit results, and runs the held-out points under `osaudit run --prereg`
  (results/claim-<id>.json): `holds` (GO) or `refuted` (STOP). A law tests a prediction, not a
  null, so it does not spend the false-discovery budget; its error rate is its level.
- contradiction: `ar` fetches the paper's full text and refuses the claim unless its quote is in
  it (`_lit`). The test's level comes from the study's false-discovery budget (LORD++), and the
  test is recorded in it: `contradicts` (GO), `supports` or `inconclusive` (STOP).

The instrument is experiments/ar_claim.py (templates/), pinned like ar_compare.py.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import _git, _lit, _run
from ._config import load
from ._schema import url, validate
from ._study import Refused, StudyError, _clean, log_path, next_test, record_test
from ._toml import front_matter

DIR = "claims"
INSTRUMENT = "experiments/ar_claim.py"
GO = {"law": {"holds"}, "contradiction": {"contradicts"}}


@dataclass
class ClaimVerdict:
    claim: str
    kind: str
    verdict: str
    decision: str            # GO | STOP, as experiment-v1 records it
    results: str
    prereg: str

    def line(self) -> str:
        return f"claim {self.claim}: {self.verdict} ({self.decision}, {self.prereg})"


def path(ident: str) -> str:
    return f"{DIR}/{ident}.toml"


def results(ident: str) -> str:
    return f"results/claim-{ident}.json"


def fit_results(ident: str) -> str:
    return f"results/claim-{ident}-fit.json"


def load_claim(root: Path, ident: str) -> dict[str, Any]:
    p = root / path(ident)
    if not p.exists():
        raise StudyError(f"{path(ident)} does not exist")
    claim = tomllib.loads(p.read_text())
    if problems := validate(claim, "claim-v1"):
        raise StudyError(f"{path(ident)}: " + "; ".join(problems))
    if claim["id"] != ident:
        raise StudyError(f"{path(ident)}: id {claim['id']!r} is not the file name")
    if claim["kind"] == "law":
        law = claim["law"]
        names = {pt["name"] for pt in law["points"]}
        if missing := (set(law["fit"]) | set(law["heldout"])) - names:
            raise StudyError(f"{path(ident)}: unknown points {sorted(missing)}")
        if set(law["fit"]) & set(law["heldout"]):
            raise StudyError(f"{path(ident)}: a point is both fitted and held out")
        if len(law["fit"]) <= len(law["form"]["basis"]):
            raise StudyError(f"{path(ident)}: {len(law['fit'])} fit points for "
                             f"{len(law['form']['basis'])} basis functions: need more")
    return claim


def _install(root: Path) -> None:
    dst = root / INSTRUMENT
    if not dst.exists():
        dst.parent.mkdir(exist_ok=True)
        dst.write_text(files("autoresearch").joinpath("templates", "ar_claim.py").read_text())
        _git.commit_all(root, "ar: the claim instrument (experiments/ar_claim.py)")


def _registered(root: Path, ident: str) -> None:
    rel = path(ident)
    if rel not in _git.ls_files(root, "HEAD") or rel in _git.dirty(root):
        raise StudyError(f"{rel} must be committed, unchanged, before its test: the claim file "
                         "is the registration")


def run(root: Path, ident: str) -> ClaimVerdict:
    cfg = load(root)
    claim = load_claim(root, ident)
    _registered(root, ident)
    out_rel = results(ident)
    if (root / out_rel).exists():
        raise StudyError(f"{out_rel} exists: claim {ident} is judged")
    _clean(root)
    _install(root)
    kind = claim["kind"]
    online = None
    if kind == "law":
        fit_rel = fit_results(ident)
        if not (root / fit_rel).exists():
            out = _run.labelled(root, ["--explore", log_path(root), "--no-input",
                                       "the fit points are measured by the claim's command"],
                                [], fit_rel,
                                ["python3", INSTRUMENT, "law-fit", path(ident)],
                                cfg.run_seconds * 50)
            if out.results is None:
                raise Refused(f"law fit {out.status}: {out.reason}")
            _git.commit_all(root, f"ar: claim {ident}, the law fitted on its fit points")
        fitted = json.loads((root / fit_rel).read_text())
        if fitted["too_wide"]:
            raise Refused(f"claim {ident}: prediction intervals at {fitted['too_wide']} are "
                          f"wider than max_width {fitted['max_width']}: the law could not be "
                          "refuted as registered (add fit points or seeds, or a wider max_width "
                          "in a new claim)")
        level = float(fitted["level"])
        alpha = round(1 - level, 10)
        inputs = [fit_rel]  # the claim file is a specification, committed before both runs
        argv = ["python3", INSTRUMENT, "law-test", path(ident), fit_rel]
        shown = ", ".join(f"{i['name']}: [{i['low']:.4g}, {i['high']:.4g}]"
                          for i in fitted["intervals"])
        fm_rule = {
            "hypothesis": f"{claim['statement']} Registered: the form {claim['law']['form']} "
                          f"predicts the held-out points within its {level:g} intervals "
                          f"({shown}), and no alternative predicts them better",
            "null": "a held-out point leaves its interval, or an alternative predicts better",
            "statistic": f"held-out means against the prediction intervals of {fit_rel}, and "
                         "mean squared error against each alternative's (verdict in "
                         f"{out_rel})",
            "go": "verdict == holds", "stop": "verdict == refuted",
        }
    else:
        paper = claim["contradiction"]["paper"]
        try:
            text = _lit.fetch(paper["url"])
        except _lit.LitError as e:
            raise Refused(f"claim {ident}: {e}") from e
        if not _lit.found(paper["quote"], text.text):
            raise Refused(f"claim {ident}: the quote is not in the text at {paper['url']}")
        _lit.keep(root, text)
        _git.commit_all(root, f"ar: claim {ident}, the attacked paper's text (lit/)")
        alpha, online = next_test(cfg, root)
        inputs = [path(ident)]
        argv = ["python3", INSTRUMENT, "contradiction", path(ident), "--alpha", repr(alpha)]
        c = claim["contradiction"]
        fm_rule = {
            "hypothesis": f"{claim['statement']} ({paper['ref']}, {paper['location']}: "
                          f"\"{paper['quote'][:200]}\")",
            "null": f"the effect of {c['metric']} in {c['attacked_setting']} has the paper's "
                    f"sign ({c['d0']}), or the design cannot tell",
            "statistic": "one-sided one-sample t-tests over seeds, each branch at alpha/2: the "
                         f"positive control in {c['paper_setting']}, TOST within the margin and "
                         f"the opposite sign in {c['attacked_setting']}, power at d0 (verdict "
                         f"in {out_rel})",
            "go": "verdict == contradicts", "stop": "verdict in (supports, inconclusive)",
        }
    prereg = f"prereg/{date.today().isoformat()}-claim-{ident}.md"
    if (root / prereg).exists():
        raise StudyError(f"{prereg} exists")
    fm = {"schema": url("prereg-v1"), "mode": "confirmatory",
          "hypothesis": fm_rule["hypothesis"], "null": fm_rule["null"],
          "experiments": [INSTRUMENT], "data": inputs, "statistic": fm_rule["statistic"],
          "alpha": alpha, "m": 1, "correction": "none", "go": fm_rule["go"],
          "stop": fm_rule["stop"], "disaster": "a run fails or prints no finite metric",
          **({"online_fdr": online} if online else {})}
    if problems := validate(fm, "prereg-v1"):
        raise StudyError("; ".join(problems))
    (root / prereg).parent.mkdir(exist_ok=True)
    (root / prereg).write_text(front_matter(fm, f"Written by `ar claim {ident}` from "
                                                f"`{path(ident)}`.\n"))
    refusals = _run.dry_run(root, prereg, inputs, out_rel, argv)
    if refusals:
        (root / prereg).unlink()
        raise Refused("osaudit refuses the claim's test: " + " | ".join(refusals))
    _git.commit_all(root, f"ar: pre-register claim {ident}")
    out = _run.labelled(root, ["--prereg", prereg], inputs, out_rel, argv, cfg.run_seconds * 50)
    if out.results is None:
        raise Refused(f"claim {ident} test {out.status}: {out.reason}")
    verdict = str(out.results["verdict"])
    if kind == "contradiction":
        record_test(root, ident, alpha, float(out.results["p_value"]),
                    verdict in ("contradicts", "supports"), out_rel)
    _git.commit_all(root, f"ar: claim {ident} {verdict}")
    return ClaimVerdict(ident, kind, verdict, "GO" if verdict in GO[kind] else "STOP",
                        out_rel, prereg)


def judged(root: Path) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(claim, results) of every judged claim, by id."""
    out = []
    for p in sorted((root / DIR).glob("*.toml")):
        r = root / results(p.stem)
        if r.exists():
            out.append((tomllib.loads(p.read_text()), json.loads(r.read_text())))
    return out
