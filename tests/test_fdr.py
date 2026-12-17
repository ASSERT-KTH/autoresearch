"""LORD++: levels from a valid gamma sequence, and the false discovery rate it promises."""

from __future__ import annotations

import math
import random
from collections.abc import Callable

from autoresearch import _doctor, _fdr, _study
from autoresearch._config import load

from .conftest import Make, git


def test_gamma_sums_to_at_most_one() -> None:
    n = 200_000
    partial = sum(_fdr.gamma(j) for j in range(1, n + 1))
    v = math.sqrt(math.log(n))
    tail = _fdr.C * 2 * math.exp(-v) * (v**3 + 3 * v**2 + 6 * v + 6)  # integral bound
    assert partial + tail <= 1


def test_levels() -> None:
    a1 = _fdr.alpha_next([], 0.05)
    assert math.isclose(a1, _fdr.gamma(1) * 0.025)
    assert _fdr.alpha_next([False], 0.05) < a1             # nothing found: the level decays
    assert _fdr.alpha_next([True], 0.05) > a1              # a discovery earns wealth back
    assert _fdr.alpha_next([True, True], 0.05) > _fdr.alpha_next([True, False], 0.05)


def mean_fdp(level: Callable[[list[bool]], float], reps: int) -> tuple[float, float]:
    """Mean false discovery proportion and power over `reps` streams of 1000 tests, 10% true
    effects (one-sided z shift 3)."""
    rng = random.Random(7)
    fdps, powers = [], []
    for _ in range(reps):
        rejected: list[bool] = []
        false = true = 0
        for _ in range(1000):
            effect = rng.random() < 0.1
            z = rng.gauss(3.0 if effect else 0.0, 1.0)
            p = 0.5 * math.erfc(z / math.sqrt(2))
            r = p <= level(rejected)
            rejected.append(r)
            false += r and not effect
            true += r and effect
        fdps.append(false / max(false + true, 1))
        powers.append(true / 100)
    return sum(fdps) / reps, sum(powers) / reps


def test_false_discovery_rate_is_controlled() -> None:
    fdr, power = mean_fdp(lambda r: _fdr.alpha_next(r, 0.05), 200)
    assert fdr <= 0.05 and power > 0.1  # controlled, and it still finds things


def test_uncorrected_levels_are_not() -> None:  # known-positive: the simulation sees a failure
    fdr, _ = mean_fdp(lambda r: 0.05, 50)
    assert fdr > 0.2


def test_doctor_finds_seeds_that_cannot_reach_the_next_level(make_study: Make) -> None:
    root = make_study(**{"confirm_seeds = 14": "confirm_seeds = 10"})
    assert "doctor/power" not in [f.rule for f in _doctor.check(root)]  # 2^-10 < alpha_1
    _study.init(root)
    _study.record_test(root, "r0", 0.00125, 0.4, False, "results/confirm-r0.json")
    git(root, "commit", "-qam", "a test that found nothing")
    found = [f for f in _doctor.check(root) if f.rule == "doctor/power"]
    assert found and "run.confirm_seeds = 13" in found[0].fix  # alpha_2 = 0.00027


def test_fixed_level_without_budget(make_study: Make) -> None:
    root = make_study(**{"[confirm]\n": '[confirm]\nfdr = "none"\n'})
    assert _study.next_test(load(root), root) == (0.05, None)
