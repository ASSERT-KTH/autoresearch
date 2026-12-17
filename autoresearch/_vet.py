"""`ar vet`: novelty before design. A reader agent checks an idea's claim against the
literature; `ar` verifies the reader's evidence, never its judgment.

The reader returns an idea-v1 `precheck`. `ar` refuses it unless it is valid, fresh, cites
enough papers, and every paper's `url` is a full text of a type agents read and `ar` fetches
(`_lit`) and holds every one of its quotes. A refused precheck goes back to the reader with
the refusals, up to `novelty.tries` turns. A verified precheck is written into the idea with
`verified` (the texts' sha256, kept under lit/, and the precheck's digest). Its verdict
decides the idea:

- it survives (a label outside NOT_SURVIVING): the idea is launchable;
- `known, new setting` with a `rewrite`: the idea is dropped, and its delta becomes a new idea
  (origin: the dropped one), vetted in its turn;
- otherwise: the idea is dropped with the verdict as reason.

An idea that fails `novelty.max_vets` vets is dropped as unverifiable. Ideas of a purpose
that makes no new claim (confirmation, instrument-validity, replication) need no precheck.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from typing import Any

from . import _git, _ideas, _lit
from ._config import Config, load
from ._schema import validate
from ._toml import dumps

NEW_CLAIM = {"open-question", "explanation", "external-validity"}
NOT_SURVIVING = {"known", "known, new setting", "new method, known result"}
NOVEL = "novel to our knowledge"
REFUSED = "vet refused: "  # the prefix of a refusal in an idea's notes


@dataclass
class Outcome:
    idea: str
    status: str               # launchable | dropped | rewritten | refused
    detail: str
    child: str | None = None

    def line(self) -> str:
        child = f" -> {self.child}" if self.child else ""
        return f"vet {self.idea}: {self.status}{child} ({self.detail})"


def precheck_schema() -> dict[str, Any]:
    doc = json.loads(files("autoresearch").joinpath("schemas", "idea-v1.json").read_text())
    pre = dict(doc["$defs"]["precheck"])
    pre["properties"] = {k: v for k, v in pre["properties"].items() if k != "verified"}
    return pre


def reply_schema() -> dict[str, Any]:
    return {"type": "object", "required": ["precheck"], "properties": {
        "precheck": precheck_schema(),
        "rewrite": {"type": "string", "minLength": 20, "description":
                    "With a verdict `known, new setting`: the claim restated as its delta "
                    "(`ours`), in one sentence, specific enough to search for."}}}


def digest(precheck: dict[str, Any]) -> str:
    body = {k: v for k, v in precheck.items() if k != "verified"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def survives(precheck: dict[str, Any]) -> bool:
    return any(label not in NOT_SURVIVING for label in precheck["verdict"])


def needs_precheck(idea: dict[str, Any]) -> bool:
    return idea.get("purpose", "open-question") in NEW_CLAIM


def verify(cfg: Config, idea: dict[str, Any], precheck: dict[str, Any],
           fetch: _lit.Fetch = _lit.fetch, today: date | None = None,
           ) -> tuple[list[str], list[_lit.Text]]:
    """Why `precheck` cannot be trusted ([] when it can), and the texts fetched."""
    assert cfg.novelty is not None
    today = today or date.today()
    doc = {**idea, "claim": idea.get("claim") or "", "precheck": precheck}
    problems = [f"precheck: {e}" for e in validate(doc, "idea-v1")]
    if problems:
        return problems, []
    age = (today - date.fromisoformat(precheck["date"])).days
    if not 0 <= age <= cfg.novelty["fresh_days"]:
        problems.append(f"search dated {precheck['date']}: not within "
                        f"{cfg.novelty['fresh_days']} days of {today}")
    papers = precheck["papers"]
    if len(papers) < cfg.novelty["min_papers"] and NOVEL not in precheck["verdict"]:
        problems.append(f"{len(papers)} papers read: at least {cfg.novelty['min_papers']}")
    texts: list[_lit.Text] = []
    for p in papers:
        try:
            t = fetch(p["url"])
        except _lit.LitError as e:
            problems.append(f"{p['ref']}: {e}")
            continue
        texts.append(t)
        for q in p["quotes"]:
            if not _lit.found(q, t.text):
                problems.append(f"{p['ref']}: quote not in the text at {p['url']}: {q[:120]!r}")
    return problems, texts


def check(root: Path, idea: dict[str, Any]) -> list[str]:
    """Offline: is the idea's precheck still the one `ar` verified, with its texts kept?"""
    pre = idea.get("precheck")
    if not isinstance(pre, dict) or "verified" not in pre:
        return ["no verified precheck"]
    v = pre["verified"]
    out = []
    if v["digest"] != digest(pre):
        out.append("precheck edited after verification (digest differs)")
    texts = {t["url"]: t["sha256"] for t in v["texts"]}
    for p in pre["papers"]:
        sha = texts.get(p["url"])
        text = _lit.kept(root, sha) if sha else None
        if text is None:
            out.append(f"{p['ref']}: no kept text for {p['url']}")
        elif any(not _lit.found(q, text) for q in p["quotes"]):
            out.append(f"{p['ref']}: a quote is not in its kept text")
    return out


def launchable(cfg: Config, root: Path, idea: dict[str, Any]) -> bool:
    if cfg.novelty is None or not needs_precheck(idea):
        return True
    pre = idea.get("precheck")
    return isinstance(pre, dict) and survives(pre) and not check(root, idea) and (
        date.today() - date.fromisoformat(pre["date"])).days <= cfg.novelty["fresh_days"]


def pending(cfg: Config, root: Path) -> list[str]:
    """Queued ideas that need a vet: no claim checked yet, or a stale or broken check."""
    out = []
    for i in _ideas.queue(root):
        idea = _ideas.load(root, i)
        if needs_precheck(idea) and not launchable(cfg, root, idea):
            out.append(i)
    return out


def payload(cfg: Config, idea: dict[str, Any], k: int, refused: list[str]) -> dict[str, Any]:
    assert cfg.novelty is not None
    return {
        "task": "novelty",
        "label": f"vet-{idea['id']}-{k}",
        "attempt": k,
        "try": k,
        "idea": {x: idea.get(x) for x in ("id", "title", "question", "claim")},
        "today": date.today().isoformat(),
        "min_papers": cfg.novelty["min_papers"],
        "search": [[*c, "QUERY"] for c in cfg.novelty["search"]],
        "readable": [{"provider": t["provider"], "url_type": t["url_type"],
                      "example": t["example"]} for t in _lit.readable_types()],
        "refused": refused,
        "reply_schema": reply_schema(),
    }


def _workspace() -> Path:
    """An empty repository for the reader: it edits nothing, reads the web."""
    space = Path(tempfile.mkdtemp(prefix="ar-reader-")) / "agent"
    space.mkdir()
    _git.git(space, "init", "-q", "-b", "main")
    _git.git(space, *_git.IDENTITY, "commit", "-q", "--allow-empty", "--no-verify", "-m",
             "reader workspace")
    return space


def _write(root: Path, idea: dict[str, Any]) -> None:
    errs = validate(idea, "idea-v1")
    if errs:
        raise ValueError(f"ideas/{idea['id']}.toml: " + "; ".join(errs))
    (root / "ideas" / f"{idea['id']}.toml").write_text(dumps(idea))


def _drop(root: Path, idea: dict[str, Any], reason: str) -> None:
    idea.update(status="dropped", reason=reason)
    _write(root, idea)
    _ideas.write_queue(root, [i for i in _ideas.queue(root) if i != idea["id"]])


def vet(root: Path, idea_id: str, agent: str | None = None,
        fetch: _lit.Fetch = _lit.fetch) -> Outcome:
    """Vet one idea, write the outcome into ideas/ and lit/, commit; return the outcome."""
    from ._agents import backend

    cfg = load(root)
    if cfg.novelty is None:
        raise ValueError("autoresearch.toml has no [novelty] table")
    idea = _ideas.load(root, idea_id)
    if not idea.get("claim"):
        _drop(root, idea, "no claim: an idea that would make a new claim states it")
        _git.commit_all(root, f"ar: vet {idea_id} dropped")
        return Outcome(idea_id, "dropped", "no claim")
    reader = cfg.reader()
    be = backend(reader, agent)
    refused: list[str] = []
    reply: dict[str, Any] = {}
    texts: list[_lit.Text] = []
    for k in range(1, cfg.novelty["tries"] + 1):
        run = be.run(_workspace(), payload(cfg, idea, k, refused),
                     int(reader.agent.get("timeout_seconds", 900)))
        reply = run.reply
        pre = reply.get("precheck")
        if not run.ok:
            refused = [f"reader failed: {run.reason}"]
        elif not isinstance(pre, dict):
            refused = ["the reply holds no `precheck` object"]
        else:
            refused, texts = verify(cfg, idea, pre, fetch)
        if not refused:
            break
    if refused:
        note = f"{REFUSED}{date.today().isoformat()}: " + "; ".join(refused)[:800]
        idea["notes"] = "\n".join(filter(None, [idea.get("notes"), note]))
        n = sum(line.startswith(REFUSED) for line in idea["notes"].splitlines())
        if n >= cfg.novelty["max_vets"]:
            _drop(root, idea, f"precheck not verifiable after {n} vets: {refused[0][:200]}")
            status = "dropped"
        else:
            _write(root, idea)
            status = "refused"
        _git.commit_all(root, f"ar: vet {idea_id} {status}")
        return Outcome(idea_id, status, refused[0][:300])
    pre = dict(reply["precheck"])
    pre["verified"] = {"by": f"ar {version('autoresearch')}",
                       "at": datetime.now(UTC).isoformat(timespec="seconds"),
                       "texts": [{"url": t.url, "sha256": t.sha256} for t in texts],
                       "digest": digest(pre)}
    for t in texts:
        _lit.keep(root, t)
    idea["precheck"] = pre
    verdict = ", ".join(f"`{v}`" for v in pre["verdict"])
    if survives(pre):
        _write(root, idea)
        _git.commit_all(root, f"ar: vet {idea_id} launchable")
        return Outcome(idea_id, "launchable", verdict)
    rewrite = reply.get("rewrite")
    if "known, new setting" in pre["verdict"] and isinstance(rewrite, str) and len(rewrite) >= 20:
        taken = {p.stem for p in (root / "ideas").glob("*.toml")}
        child = _ideas.slug(f"{idea['title']} delta", taken)
        doc = {k: v for k, v in idea.items() if k not in ("precheck", "notes", "reason")}
        doc.update(id=child, title=f"{idea['title'][:90]} (delta)", claim=rewrite,
                   status="open", added=date.today().isoformat(), origin=[f"ideas/{idea_id}.toml"])
        _write(root, doc)
        _drop(root, idea, f"precheck {verdict}; rewritten as its delta: ideas/{child}.toml")
        q = _ideas.queue(root)
        _ideas.write_queue(root, [*q, child])
        _git.commit_all(root, f"ar: vet {idea_id} rewritten as {child}")
        return Outcome(idea_id, "rewritten", verdict, child)
    _drop(root, idea, f"precheck {verdict}: {pre['known'][:300]}")
    _git.commit_all(root, f"ar: vet {idea_id} dropped")
    return Outcome(idea_id, "dropped", verdict)


def vet_pending(root: Path, limit: int | None = None, agent: str | None = None,
                fetch: _lit.Fetch = _lit.fetch) -> list[Outcome]:
    cfg = load(root)
    if cfg.novelty is None:
        return []
    todo = pending(cfg, root)
    return [vet(root, i, agent, fetch) for i in todo[:cfg.novelty["per_round"]
                                                     if limit is None else limit]]


def search_probe(cfg: Config) -> list[str]:
    """Each search command runs once with a query: what fails, [] when all run."""
    assert cfg.novelty is not None
    out = []
    for c in cfg.novelty["search"]:
        try:
            r = subprocess.run([*c, "transformer attention"], capture_output=True, text=True,
                               timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            out.append(f"{' '.join(c)}: {e}")
            continue
        if r.returncode != 0 or not r.stdout.strip():
            tail = (r.stderr.strip().splitlines() or [""])[-1][:200]
            out.append(f"{' '.join(c)} exited {r.returncode}, printed nothing: {tail}")
    return out
