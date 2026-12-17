"""Vendor webfetch-papers' measurements as `autoresearch/data/readable.json`.

    python scripts/vendor_readable.py PATH/TO/webfetch-papers

A URL type is readable iff an agent got its FULL_TEXT in the measurements (Claude:
webfetch_preprint_status.json, Codex: codex_web_status.json) and `ar`'s own fetcher
(curl_cffi, cffi_requests_status.json) got HTTP 200 and at least MIN_BYTES: a smaller
answer is a challenge or JavaScript stub (OpenReview's PDF URL, PMC), not the paper. Each
readable type gets a URL pattern, written here by hand and checked against the measured
example URL.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {  # (provider, url_label) -> regex over the full URL
    ("arXiv", "full-text HTML"): r"^https?://(www\.)?arxiv\.org/html/[^/?#]+",
    ("arXiv", "PDF"): r"^https?://(www\.)?arxiv\.org/pdf/[^?#]+",
    ("ar5iv", "full-text HTML"): r"^https?://ar5iv(\.labs)?\.arxiv\.org/html/[^/?#]+",
    ("EarthArXiv", "PDF"): r"^https?://eartharxiv\.org/repository/object/\d+/download/\d+/?$",
    ("PREPRINTS.org", "PDF"): r"^https?://www\.preprints\.org/frontend/manuscript/[0-9a-f]+/download_pub$",
    ("Internet Archive", "PDF direct"): r"^https?://archive\.org/download/[^/]+/[^/]+\.pdf$",
    ("PubMed Central", "full-text page"):
        r"^https?://(www\.ncbi\.nlm\.nih\.gov/pmc|pmc\.ncbi\.nlm\.nih\.gov)/articles/PMC\d+/?$",
    ("PLOS ONE", "full-text page"): r"^https?://journals\.plos\.org/plosone/article\?id=10\.",
    ("ACL Anthology", "PDF"): r"^https?://aclanthology\.org/[^/]+\.pdf$",
    ("NeurIPS", "PDF"): r"^https?://(proceedings|papers)\.neurips\.cc/paper_files/paper/\d+/file/[^/]+\.pdf$",
    ("DIVA Portal", "PDF direct"): r"^https?://[a-z]+\.diva-portal\.org/smash/get/diva2:\d+/FULLTEXT\d+\.pdf$",
    ("F1000Research", "full-text page"): r"^https?://f1000research\.com/articles/\d+-\d+(/v\d+)?$",
    ("OpenReview", "PDF"): r"^https?://openreview\.net/pdf\?id=[\w-]+$",
}
MIN_BYTES = 50_000
AGENTS = {"claude": "webfetch_preprint_status.json", "codex": "codex_web_status.json"}


def main(src: Path) -> None:
    full: dict[tuple[str, str], dict[str, object]] = {}
    for agent, name in AGENTS.items():
        for r in json.loads((src / name).read_text())["results"]:
            if r.get("status") == "FULL_TEXT":
                e = full.setdefault((r["provider"], r["url_label"]), {"example": r["url"],
                                                                     "agents": []})
                e["agents"].append(agent)  # type: ignore[union-attr]
    ours = {(r["provider"], r["url_label"]): r["http_code"] == 200 and
            (r["content_length"] or 0) >= MIN_BYTES
            for r in json.loads((src / "cffi_requests_status.json").read_text())["results"]}
    out = []
    for key, e in sorted(full.items()):
        if not ours.get(key):
            continue  # what ar cannot fetch, it cannot verify
        if key not in PATTERNS:
            sys.exit(f"no pattern for {key}: add one to PATTERNS")
        if not re.match(PATTERNS[key], str(e["example"])):
            sys.exit(f"the pattern of {key} misses its measured example {e['example']}")
        out.append({"provider": key[0], "url_type": key[1], "pattern": PATTERNS[key],
                    "agents": e["agents"], "example": e["example"]})
    commit = subprocess.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture_output=True,
                            text=True, check=True).stdout.strip()
    doc = {"source": "https://github.com/monperrus/webfetch-papers", "commit": commit,
           "rule": f"FULL_TEXT for an agent; HTTP 200 and >= {MIN_BYTES} bytes for curl_cffi",
           "readable": out}
    dst = Path(__file__).resolve().parents[1] / "autoresearch" / "data" / "readable.json"
    dst.write_text(json.dumps(doc, indent=1) + "\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
