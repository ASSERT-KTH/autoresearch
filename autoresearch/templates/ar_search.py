"""Summarize a study's search from its ledger; print JSON.

Written into a study's `experiments/` by `ar init` and pinned there.

    python experiments/ar_search.py ar/ledger.jsonl

Output: attempts per decision, the baseline and best metric on the explore data, the noise
floor and the keep threshold. Standard library only.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def main() -> None:
    lines = [json.loads(s) for s in Path(sys.argv[1]).read_text().splitlines() if s.strip()]
    base = next(x for x in lines if x["decision"] == "baseline")
    tried = [x for x in lines if x["decision"] != "baseline"]
    kept = [x for x in tried if x["decision"] == "keep"]
    decisions = Counter(x["decision"] for x in tried)
    print(json.dumps({
        "attempts": len(tried),
        "decisions": {d: decisions.get(d, 0) for d in
                      ("keep", "discard", "rejected", "crash", "timeout")},
        "baseline": base["metric"],
        "best": kept[-1]["metric"] if kept else base["metric"],
        "noise_sd": base["noise_sd"],
        "threshold": base["threshold"],
    }))


if __name__ == "__main__":
    main()
