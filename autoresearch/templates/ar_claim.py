"""Judge a registered claim (claims/<id>.toml, claim-v1) and print JSON. Standard library only.

Written into a study's `experiments/` by `ar claim` and pinned there: the instrument of every
law and contradiction run, so `osaudit run` records it.

    python experiments/ar_claim.py law-fit CLAIM
    python experiments/ar_claim.py law-test CLAIM FIT_RESULTS
    python experiments/ar_claim.py contradiction CLAIM --alpha A
    python experiments/ar_claim.py prediction CLAIM --alpha A
    python experiments/ar_claim.py law-recheck CLAIM        (fit and test in one run)

Options of every command: --param NAME=VALUE (overrides the claim's `params`, substituted as
{NAME} in its command), --seed-offset N (added to every seed: a recheck measures on seeds that
the claim's own test does not).

law-fit runs the claim's command at its fit points only, fits the registered form and each
alternative by least squares (linear in their basis functions, on the identity or log scale),
and prints the form's prediction intervals at the held-out points. law-test runs the held-out
points only (after registration) and applies the registered rule: `refuted` if a held-out mean
leaves its interval or an alternative predicts the held-out means better (squared error),
`holds` otherwise.

contradiction runs the command in the paper's setting (the positive control) and in the
attacked setting, over seeds, with one-sided t-tests on the per-seed effects, each branch at
alpha/2: `supports` if the attacked effect has the paper's sign; `contradicts` if the positive
control reproduces the paper's sign, the design has the registered power at the paper's effect
d0, and the attacked effect is within +-margin of zero (TOST) or has the opposite sign;
`inconclusive` otherwise.

prediction runs the command for the predictor and each baseline on the same held-out items,
drawn from seeds that `secrets` gives at run time (after the predictor was committed and the
test registered), and compares accuracies with an exact one-sided sign-flip test per baseline,
paired by seed. `predicts` if it beats every baseline at alpha (an intersection-union test:
no correction), `no better` otherwise.
"""

from __future__ import annotations

import ast
import itertools
import json
import math
import operator
import secrets
import subprocess
import sys
import tomllib
from typing import Any

# ---- statistics (Student t through the regularized incomplete beta function) ----


def _betacf(a: float, b: float, x: float) -> float:
    tiny, qab, qap, qam = 1e-300, a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        for aa in (m * (b - m) * x / ((qam + m2) * (a + m2)),
                   -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))):
            d = 1 + aa * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + aa / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1) < 1e-15:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log(1 - x))
    if x < (a + 1) / (a + b + 2):
        return front * _betacf(a, b, x) / a
    return 1 - front * _betacf(b, a, 1 - x) / b


def t_sf(t: float, df: float) -> float:
    """P(T > t) for Student's t with df degrees of freedom."""
    tail = 0.5 * betainc(df / 2, 0.5, df / (df + t * t))
    return tail if t > 0 else 1 - tail


def t_ppf(q: float, df: float) -> float:
    """The q-quantile of Student's t (q > 0.5), by bisection."""
    lo, hi = 0.0, 1e4
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if 1 - t_sf(mid, df) < q else (lo, mid)
    return (lo + hi) / 2


def mean_se(xs: list[float]) -> tuple[float, float, float]:
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m, sd, sd / math.sqrt(n)


def one_sided_p(xs: list[float], shift: float = 0.0) -> float:
    """p of H0: mean <= shift against mean > shift (one-sample t)."""
    m, _, se = mean_se(xs)
    if se == 0:
        return 0.0 if m > shift else 1.0
    return t_sf((m - shift) / se, len(xs) - 1)


# ---- forms: linear in their basis functions ----

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow}
_FUN = {"log": math.log, "exp": math.exp, "sqrt": math.sqrt}


def basis_value(expr: str, x: float) -> float:
    def ev(n: ast.AST) -> float:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, int | float):
            return float(n.value)
        if isinstance(n, ast.Name) and n.id == "x":
            return x
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return float(_OPS[type(n.op)](ev(n.left), ev(n.right)))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUN
                and len(n.args) == 1):
            return float(_FUN[n.func.id](ev(n.args[0])))
        sys.exit(f"ar_claim: {expr!r}: only x, numbers, + - * / **, log, exp, sqrt")
    return ev(ast.parse(expr, mode="eval"))


def solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-12:
            sys.exit("ar_claim: the basis functions are collinear at the fit points")
        m[c], m[p] = m[p], m[c]
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c], strict=True)]
    return [m[i][n] / m[i][i] for i in range(n)]


def inverse(a: list[list[float]]) -> list[list[float]]:
    n = len(a)
    cols = [solve(a, [1.0 if i == j else 0.0 for i in range(n)]) for j in range(n)]
    return [[cols[j][i] for j in range(n)] for i in range(n)]


def scale(y: float, how: str) -> float:
    if how == "log":
        if y <= 0:
            sys.exit(f"ar_claim: a log-scale form needs positive values, got {y}")
        return math.log(y)
    return y


def unscale(y: float, how: str) -> float:
    return math.exp(y) if how == "log" else y


def fit(form: dict[str, Any], xs: list[float], ys: list[float]) -> dict[str, Any]:
    basis, how = form["basis"], form.get("y", "identity")
    rows = [[basis_value(b, x) for b in basis] for x in xs]
    zs = [scale(y, how) for y in ys]
    p, n = len(basis), len(xs)
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(p)] for i in range(p)]
    xty = [sum(r[i] * z for r, z in zip(rows, zs, strict=True)) for i in range(p)]
    beta = solve(xtx, xty)
    rss = sum((z - sum(b * v for b, v in zip(beta, r, strict=True))) ** 2
              for r, z in zip(rows, zs, strict=True))
    return {"basis": basis, "y": how, "beta": beta, "n": n, "p": p,
            "s2": rss / (n - p) if n > p else None, "xtx_inv": inverse(xtx)}


def predict(f: dict[str, Any], x: float, level: float | None = None) -> dict[str, float]:
    row = [basis_value(b, x) for b in f["basis"]]
    z = sum(b * v for b, v in zip(f["beta"], row, strict=True))
    out = {"x": x, "mean": unscale(z, f["y"])}
    if level is not None:
        lev = sum(row[i] * f["xtx_inv"][i][j] * row[j]
                  for i in range(len(row)) for j in range(len(row)))
        half = t_ppf(1 - (1 - level) / 2, f["n"] - f["p"]) * math.sqrt(f["s2"] * (1 + lev))
        out["low"], out["high"] = unscale(z - half, f["y"]), unscale(z + half, f["y"])
    return out


def sign_flip_p(diffs: list[float]) -> float:
    """One-sided exact p: share of sign assignments whose mean is >= the observed mean."""
    observed, total, hits = sum(diffs), 0, 0
    for signs in itertools.product((1, -1), repeat=len(diffs)):
        total += 1
        hits += sum(s * d for s, d in zip(signs, diffs, strict=True)) >= observed - 1e-12
    return hits / total


# ---- runs ----

PARAMS: dict[str, str] = {}   # --param, over the claim's `params`
OFFSET = 0                    # --seed-offset


def measure(cmd: list[str], subst: dict[str, str], metric: str) -> float:
    if "seed" in subst:
        subst = {**subst, "seed": str(int(subst["seed"]) + OFFSET)}
    argv = [a.format_map(_Keep({**PARAMS, **subst})) for a in cmd]
    r = subprocess.run(argv, stdout=subprocess.PIPE, text=True, check=False)
    if r.returncode != 0:
        sys.exit(f"ar_claim: {' '.join(argv)} exited {r.returncode}")
    try:
        v = json.loads(r.stdout)[metric]
    except (ValueError, KeyError, TypeError):
        sys.exit(f"ar_claim: {' '.join(argv)} printed no JSON object with {metric!r}")
    if not isinstance(v, int | float) or not math.isfinite(v):
        sys.exit(f"ar_claim: {metric} = {v!r} is not a finite number")
    return float(v)


class _Keep(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def points(law: dict[str, Any], names: list[str]) -> list[dict[str, Any]]:
    by = {p["name"]: p for p in law["points"]}
    out = []
    for name in names:
        x = float(by[name]["x"])
        vals = [measure(law["command"], {"point": name, "x": repr(x), "seed": str(s)},
                        law["metric"]) for s in range(law.get("seeds", 1))]
        out.append({"name": name, "x": x, "values": vals, "mean": sum(vals) / len(vals)})
    return out


def law_fit(claim: dict[str, Any]) -> dict[str, Any]:
    law = claim["law"]
    pts = points(law, law["fit"])
    xs, ys = [p["x"] for p in pts], [p["mean"] for p in pts]
    main = fit(law["form"], xs, ys)
    if main["s2"] is None:
        sys.exit("ar_claim: a form needs more fit points than basis functions")
    level = float(law.get("level", 0.95))
    by = {p["name"]: p for p in law["points"]}
    intervals = []
    for name in law["heldout"]:
        pr = predict(main, float(by[name]["x"]), level)
        intervals.append({"name": name, **pr, "width": pr["high"] - pr["low"]})
    alts = [{"name": a["name"], **fit(a, xs, ys)} for a in law.get("alternatives", [])]
    return {"claim": claim["id"], "fit_points": pts, "form": main, "level": level,
            "intervals": intervals, "max_width": law["max_width"],
            "too_wide": [i["name"] for i in intervals if i["width"] > law["max_width"]],
            "alternatives": alts}


def law_test(claim: dict[str, Any], fitted: dict[str, Any]) -> dict[str, Any]:
    law = claim["law"]
    pts = points(law, law["heldout"])
    by = {i["name"]: i for i in fitted["intervals"]}
    rows = []
    for p in pts:
        iv = by[p["name"]]
        rows.append({**p, "predicted": iv["mean"], "low": iv["low"], "high": iv["high"],
                     "inside": iv["low"] <= p["mean"] <= iv["high"]})
    mse = sum((r["mean"] - r["predicted"]) ** 2 for r in rows) / len(rows)
    better = []
    for a in fitted["alternatives"]:
        e = sum((r["mean"] - predict(a, r["x"])["mean"]) ** 2 for r in rows) / len(rows)
        if e < mse:
            better.append({"name": a["name"], "mse": e})
    if fitted["too_wide"]:
        verdict = "inconclusive"
    elif not all(r["inside"] for r in rows) or better:
        verdict = "refuted"
    else:
        verdict = "holds"
    return {"claim": claim["id"], "heldout": rows, "mse": mse, "better_alternatives": better,
            "verdict": verdict}


def contradiction(claim: dict[str, Any], alpha: float) -> dict[str, Any]:
    c = claim["contradiction"]
    n = int(c["seeds"])
    sign = 1.0 if c["d0"] > 0 else -1.0
    margin = float(c.get("margin", abs(c["d0"]) / 2))
    target = float(c.get("power", 0.8))

    def effects(setting: str) -> list[float]:
        return [measure(c["command"], {"setting": setting, "seed": str(s)}, c["metric"])
                for s in range(n)]

    pos, att = effects(c["paper_setting"]), effects(c["attacked_setting"])
    a = alpha / 2  # two branches, supports and contradicts: the claim's p is 2 min(p)
    p_control = one_sided_p([sign * x for x in pos])
    p_supports = one_sided_p([sign * x for x in att])
    p_opposite = one_sided_p([-sign * x for x in att])
    p_equiv = max(one_sided_p(att, -margin), one_sided_p([-x for x in att], -margin))
    p_contra = max(p_control, min(1.0, 2 * min(p_equiv, p_opposite)))
    m, sd, se = mean_se(att)
    power = (t_sf(t_ppf(1 - a, n - 1) - abs(c["d0"]) / se, n - 1) if se > 0 else 1.0)
    if p_supports < a and p_contra >= a:
        verdict = "supports"
    elif p_contra < a and power >= target and p_supports >= a:
        verdict = "contradicts"
    else:
        verdict = "inconclusive"
    return {"claim": claim["id"], "alpha": alpha, "seeds": n,
            "paper_setting": {"values": pos, "mean": sum(pos) / n, "p": p_control},
            "attacked_setting": {"values": att, "mean": m, "sd": sd},
            "d0": c["d0"], "margin": margin, "power": power, "power_target": target,
            "p_supports": p_supports, "p_equivalence": p_equiv, "p_opposite": p_opposite,
            "p_contradicts": p_contra, "p_value": min(1.0, 2 * min(p_contra, p_supports)),
            "verdict": verdict}


def prediction(claim: dict[str, Any], alpha: float) -> dict[str, Any]:
    pr = claim["prediction"]
    seeds = [secrets.randbits(31) for _ in range(int(pr["seeds"]))]

    def accuracy(predictor: str) -> list[float]:
        return [measure(pr["command"], {"predictor": predictor, "seed": str(s)}, pr["metric"])
                for s in seeds]

    mine = accuracy(pr["predictor"])
    rows = []
    for b in pr["baselines"]:
        theirs = accuracy(b)
        diffs = [x - y for x, y in zip(mine, theirs, strict=True)]
        rows.append({"baseline": b, "values": theirs, "mean": sum(theirs) / len(theirs),
                     "diff_mean": sum(diffs) / len(diffs), "p": sign_flip_p(diffs)})
    p = max(r["p"] for r in rows)
    return {"claim": claim["id"], "alpha": alpha, "seeds": [s + OFFSET for s in seeds],
            "predictor": {"name": pr["predictor"], "values": mine, "mean": sum(mine) / len(mine)},
            "baselines": rows, "p_value": p, "verdict": "predicts" if p < alpha else "no better"}


def law_recheck(claim: dict[str, Any]) -> dict[str, Any]:
    fitted = law_fit(claim)
    out = law_test(claim, fitted)
    out["intervals"] = fitted["intervals"]
    return out


def main() -> None:
    global OFFSET
    args = sys.argv[1:]
    commands = ("law-fit", "law-test", "law-recheck", "contradiction", "prediction")
    if len(args) < 2 or args[0] not in commands:
        sys.exit(__doc__)
    for i, a in enumerate(args):
        if a == "--param":
            k, _, v = args[i + 1].partition("=")
            PARAMS[k] = v
        elif a == "--seed-offset":
            OFFSET = int(args[i + 1])
    with open(args[1], "rb") as f:
        claim = tomllib.load(f)
    PARAMS.update({k: str(v) for k, v in claim.get("params", {}).items() if k not in PARAMS})
    alpha = float(args[args.index("--alpha") + 1]) if "--alpha" in args else 0.0
    if args[0] == "law-fit":
        out = law_fit(claim)
    elif args[0] == "law-test":
        with open(args[2]) as f:
            out = law_test(claim, json.load(f))
    elif args[0] == "law-recheck":
        out = law_recheck(claim)
    elif args[0] == "contradiction":
        out = contradiction(claim, alpha)
    else:
        out = prediction(claim, alpha)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
