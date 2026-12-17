"""The literature reader: which URLs count, text extraction, verbatim quote finding."""

from __future__ import annotations

import zlib

import pytest

from autoresearch import _lit

PAPER = "https://arxiv.org/html/1706.03762"
REAL = ("The dominant sequence transduction models are based on complex recurrent or "
        "convolutional neural networks that include an encoder and a decoder.")


@pytest.mark.parametrize(("url", "ok"), [
    (PAPER, True),
    ("https://arxiv.org/pdf/1706.03762v7", True),
    ("https://aclanthology.org/2023.acl-long.1.pdf", True),
    ("https://arxiv.org/abs/1706.03762", False),            # an abstract page
    ("https://openreview.net/pdf?id=rJ4km2R5t7", False),    # a stub for curl_cffi
    ("https://www.semanticscholar.org/paper/abc", False),
])
def test_readable(url: str, ok: bool) -> None:
    assert (_lit.readable(url) is not None) is ok


@pytest.mark.parametrize(("quote", "text", "ok"), [
    ("the value is decoded at layer twelve", "so the value is\ndecoded at  layer twelve.", True),
    ("the value is decodable at layer twelve", "the value is decod-\nable at layer twelve", True),
    ("trained on English-to-German pairs here", "trained on English-\nto-German pairs here", True),
    ("the \u201cbinding\u201d is stale \u2013 not new", 'the "binding" is stale - not new', True),
    ("a \ufb01xed rule set predicts most errors", "a fixed rule set predicts most errors", True),
    ("the value is decoded at layer eleven", "the value is decoded at layer twelve", False),
    ("", "anything", False),
])
def test_found(quote: str, text: str, ok: bool) -> None:
    assert _lit.found(quote, text) is ok


def test_html_text_skips_scripts_and_reads_math_once() -> None:
    html = (b"<html><head><title>t</title></head><body><script>var x=1;</script>"
            b"<p>Loss is <math alttext='x^2'><mi>x</mi></math> here.</p></body></html>")
    text = _lit.extract(html, "text/html")
    assert "var x" not in text and text.count("x^2") == 1 and "Loss is" in text


def pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF showing `lines`, one per line."""
    ops = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({x}) Tj T*" for x in lines) + " ET"
    stream = zlib.compress(ops.encode())
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(stream) + stream
            + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % x for x in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objs) + 1, xref)


def test_pdf_hyphenated_line_break() -> None:  # boundary: a word split across lines
    text = _lit.extract(pdf(["The value is decod-", "able at layer twelve."]), "application/pdf")
    assert _lit.found("The value is decodable at layer twelve.", text)
    assert not _lit.found("The value is readable at layer twelve.", text)


def test_fetch_refuses_short_texts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_lit, "_get", lambda url: (b"<p>Abstract only.</p>", "text/html"))
    with pytest.raises(_lit.LitError, match="not a full text"):
        _lit.fetch(PAPER)


def test_fetch_refuses_unreadable_types() -> None:
    with pytest.raises(_lit.LitError, match="not a URL type"):
        _lit.fetch("https://arxiv.org/abs/1706.03762")


def test_real_paper() -> None:  # against the live source: the instrument's reference
    try:
        t = _lit.fetch(PAPER)
    except _lit.LitError as e:
        pytest.skip(f"no network: {e}")
    assert _lit.found(REAL, t.text)                                    # known-positive
    assert not _lit.found(REAL.replace("dominant", "leading"), t.text)  # known-negative
