"""Unit checks for the fill host's page selection and draft rules (no Chrome, no LLM).

Run: python3 extensions/brain/host/test_retrieval.py
"""
import tempfile
from pathlib import Path

import brain_fill_host as host


def test_all() -> None:
    # Round-robin: each search's best page lands before any search's second-best.
    assert host.pick_paths(["me.md"], [["a", "b", "c"], ["d", "a"], ["e"]], limit=5) == ["me.md", "a", "d", "e", "b"]

    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        (vault / "_meta").mkdir()
        (vault / "_meta" / "profile.md").write_text(
            "| Fact | Value | Confidence |\n|---|---|---|\n| name | Ada Lovelace | 0.9 |\n")
        (vault / "entities").mkdir()
        (vault / "entities" / "ada.md").write_text("---\ntitle: Ada\n---\n# Ada\n")
        (vault / "entities" / "babbage.md").write_text("---\ntitle: Charles Babbage\n---\n")
        assert host.owner_names(vault) == ["Ada Lovelace"]
        assert host.owner_pages(vault) == ["entities/ada.md"]
        assert host.read_page(vault, "../outside.md") is None  # no escaping the vault

    form = {"fields": [
        {"id": "f0", "label": "Email", "type": "text"},
        {"id": "f1", "label": "Which research agenda are you most excited about and why?", "type": "textarea"},
        {"id": "f2", "label": "Do you need a visa?", "type": "radio", "options": ["Yes", "No"]},
    ]}
    fills = host.coerce_fills({"fills": [
        {"id": "f0", "value": "guess@x.com", "confidence": 0.9, "draft": True},
        {"id": "f1", "value": "Agent security…", "confidence": 0.9, "draft": True},
        {"id": "f2", "value": "No", "confidence": 0.8, "draft": True},
    ]}, form)
    assert [(f["id"], f["confidence"], f["draft"]) for f in fills] == [("f1", 0.5, True)], fills
    assert host.question_topics(form) == [host.expand_topic(host.build_topic({"fields": [form["fields"][1]]}))]
    searches = host.form_searches(form)
    assert host.IDENTITY_PROBE in searches and not any("Email" in s for s in searches[:-1]), searches


if __name__ == "__main__":
    test_all()
    print("ok")
