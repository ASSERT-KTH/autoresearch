"""The literature `ar` reads itself: fetch a paper's full text, keep it, find quotes in it.

A precheck's quotes are trusted only once found here, in a text `ar` fetched from the url the
reader says it read. Only URL types that agents read in full and that `ar` can fetch are
accepted (`data/readable.json`, vendored from webfetch-papers by scripts/vendor_readable.py),
and a text shorter than MIN_CHARS is refused: an abstract page or a bot challenge is not a
paper. Texts are kept as `lit/<sha256>.txt` in the study, so a check can be redone offline.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from typing import Any

DIR = "lit"
MIN_CHARS = 15_000  # a short workshop paper has more; an abstract page has less
TIMEOUT = 60


class LitError(Exception):
    """A paper `ar` cannot read: unreadable URL type, fetch failure, too short a text."""


@dataclass
class Text:
    url: str
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


@cache
def readable_types() -> list[dict[str, Any]]:
    doc = json.loads(files("autoresearch").joinpath("data", "readable.json").read_text())
    return list(doc["readable"])


def readable(url: str) -> dict[str, Any] | None:
    """The readable URL type `url` is of, or None."""
    return next((t for t in readable_types() if re.match(t["pattern"], url)), None)


def _get(url: str) -> tuple[bytes, str]:
    """GET with a browser's TLS fingerprint (curl_cffi), else plain urllib."""
    try:
        from curl_cffi import requests

        r = requests.get(url, impersonate="chrome124", timeout=TIMEOUT)
        if r.status_code == 200:
            return r.content, r.headers.get("content-type", "")
    except Exception:  # noqa: BLE001  (any failure: try the plain client)
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read(), resp.headers.get("content-type", "")
    except OSError as e:
        raise LitError(f"{url}: {e}") from e


class _Html(HTMLParser):
    SKIP = {"script", "style", "noscript", "head", "nav", "footer", "svg"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.depth += 1
        elif tag == "math":  # MathML: its plain-text rendering, once
            alt = dict(attrs).get("alttext")
            if alt and not self.depth:
                self.out.append(f" {alt} ")
            self.depth += 1

    def handle_endtag(self, tag: str) -> None:
        if (tag in self.SKIP or tag == "math") and self.depth:
            self.depth -= 1
        elif tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "br", "tr", "section"}:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.depth:
            self.out.append(data)


def extract(body: bytes, content_type: str) -> str:
    if body[:5] == b"%PDF-" or "pdf" in content_type:
        from pypdf import PdfReader

        try:
            reader = PdfReader(io.BytesIO(body), strict=False)
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:  # noqa: BLE001  (pypdf raises many kinds)
            raise LitError(f"unreadable PDF: {e}") from e
    p = _Html()
    p.feed(body.decode("utf-8", errors="replace"))
    return "".join(p.out)


Fetch = Callable[[str], Text]


def fetch(url: str) -> Text:
    """The full text at `url`, extracted; LitError if it is not a readable full text."""
    if readable(url) is None:
        raise LitError(f"{url}: not a URL type agents read in full and ar can fetch "
                       "(see autoresearch/data/readable.json)")
    body, ctype = _get(url)
    text = extract(body, ctype)
    if len(text) < MIN_CHARS:
        raise LitError(f"{url}: {len(text)} characters, not a full text (< {MIN_CHARS})")
    return Text(url, text)


def keep(root: Path, t: Text) -> str:
    """Store the text under lit/ and return its path relative to the study."""
    (root / DIR).mkdir(exist_ok=True)
    rel = f"{DIR}/{t.sha256}.txt"
    (root / rel).write_text(t.text)
    return rel


def kept(root: Path, sha256: str) -> str | None:
    p = root / DIR / f"{sha256}.txt"
    return p.read_text() if p.exists() else None


_PUNCT = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                        "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00ad": None,
                        "\u2010": "-", "\u2011": "-"})


def _forms(s: str) -> tuple[str, str]:
    """Two whitespace-free normal forms: hyphens at line ends kept, and joined."""
    s = unicodedata.normalize("NFKC", s).translate(_PUNCT)
    joined = re.sub(r"-\s*\n\s*", "", s)
    return re.sub(r"\s+", "", s), re.sub(r"\s+", "", joined)


def found(quote: str, text: str) -> bool:
    """Whether `quote` is verbatim in `text`, up to Unicode compatibility forms, typographic
    quotes and dashes, whitespace and line-end hyphenation (in either the quote or the text).
    """
    q_kept, q_joined = _forms(quote)
    t_kept, t_joined = _forms(text)
    return any(q and q in t for q in (q_kept, q_joined) for t in (t_kept, t_joined))
