from __future__ import annotations

from autoresearch._report import Printer, fmt


def test_fmt_four_significant_digits() -> None:
    assert fmt(0.0123456) == "0.01235"
    assert fmt(0.193654) == "0.1937"  # within half a unit of the last digit
    assert fmt(12) == "12" and fmt(3.0) == "3" and fmt(0) == "0"
    assert fmt(1 / 1024) == "0.0009766"


def test_printer_declares_negated_derivation() -> None:
    p = Printer()
    assert p(-0.193654, "search.baseline") == "-0.1937"
    assert p(0.5, "x") == "0.5000"
    assert p.derive == [{"value": "0.1937", "expr": "0 - search.baseline"}]
