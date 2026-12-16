from __future__ import annotations

from autoresearch import _ideas

from .conftest import Make


def test_valid_idea_queued_invalid_refused(make_study: Make) -> None:
    root = make_study()
    written, problems = _ideas.add(root, [{"title": "Use more epochs", "question": "Q"},
                                          {"title": "", "question": "no title"}, "junk"],
                                   "ar/ledger.jsonl#1")
    assert written == ["use-more-epochs"] and len(problems) == 2
    assert _ideas.queue(root) == ["use-more-epochs"]
    _ideas.start(root, "use-more-epochs", "autoresearch", "attempt 2: keep")
    assert _ideas.queue(root) == []
    assert _ideas.load(root, "use-more-epochs")["status"] == "started"


def test_slug_is_unique() -> None:
    assert _ideas.slug("A b", {"a-b"}) == "a-b-2"
