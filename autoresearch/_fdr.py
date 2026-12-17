"""One false-discovery budget for the whole study: LORD++ (Ramdas, Yang, Wainwright and Jordan,
"Online control of the false discovery rate with decaying memory", NeurIPS 2017).

`ar forever` makes confirmatory tests without end, so no correction that needs the number of
tests in advance applies. LORD++ gives test t its level alpha_t from the tests before it, so
that the expected share of false discoveries among all discoveries stays at most `level`
however many tests follow (for independent p-values):

    alpha_t = gamma_t W0 + (level - W0) gamma_{t - tau_1} + level * sum_{j >= 2} gamma_{t - tau_j}

where tau_j is the test number of the j-th discovery, W0 <= level the initial wealth (level/2
by default), and gamma a positive sequence summing to at most 1. Each discovery earns wealth
back, so a study that keeps finding things can keep testing at useful levels; one that finds
nothing tests at ever smaller levels.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

# Ramdas et al.'s constant. sum_j log(max(j,2)) / (j exp(sqrt(log j))) = 12.645 (exact sum to
# 1e7 plus the integral bound of the tail), so sum(gamma) = 0.913 <= 1: valid, a little
# conservative (tests/test_fdr.py checks it).
C = 0.0722


def gamma(j: int) -> float:
    if j <= 0:
        return 0.0
    return C * math.log(max(j, 2)) / (j * math.exp(math.sqrt(math.log(j))))


def alpha_next(rejected: Sequence[bool], level: float, w0: float | None = None) -> float:
    """The level of test t = len(rejected) + 1, given which earlier tests were discoveries."""
    w0 = level / 2 if w0 is None else w0
    if not 0 < w0 <= level:
        raise ValueError(f"initial wealth {w0} must be in (0, {level}]")
    t = len(rejected) + 1
    taus = [i + 1 for i, r in enumerate(rejected) if r]
    a = gamma(t) * w0
    if taus:
        a += (level - w0) * gamma(t - taus[0])
        a += level * sum(gamma(t - tau) for tau in taus[1:])
    return a
