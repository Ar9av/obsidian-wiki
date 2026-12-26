"""Unit checks for the fill host's page selection and draft rules (no Chrome, no LLM).

Run: python3 extensions/brain/host/test_retrieval.py
"""
import tempfile
from pathlib import Path
from unittest import mock

import brain_fill_host as host


def test_all() -> None:
    # Only the test vaults' owner names, never this machine's ~/.obsidian-wiki/config.
    host.CONFIG_DIR = Path(tempfile.mkdtemp())
    host.os.environ.pop(host.OWNER_KEY, None)

    # Round-robin: each search's best page lands before any search's second-best.
    assert host.pick_paths(["me.md"], [["a", "b", "c"], ["d", "a"], ["e"]], limit=5) == ["me.md", "a", "d", "e", "b"]

    # The owner's name comes from this machine's config first; the check must not see the real one.
    # Patched, not assigned: test_host.py shares this module in the same pytest run.
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(host.os.environ), \
            mock.patch.object(host, "CONFIG_DIR", Path(tmp) / "no-config"):
        vault = Path(tmp)
        host.os.environ.pop(host.OWNER_KEY, None)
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
    # An essay naming the company is still an essay.
    essay = {"fields": [{"id": "f0", "label": "What is your company going to make?", "type": "textarea"}]}
    assert host.coerce_fills({"fills": [{"id": "f0", "value": "A control plane", "draft": True}]}, essay), essay
    assert host.question_topics(form) == [host.expand_topic(host.build_topic({"fields": [form["fields"][1]]}))]
    searches = host.form_searches(form)
    assert host.IDENTITY_PROBE in searches and not any("Email" in s for s in searches[:-1]), searches

    # Contact scan: the owner's email lives only in a deep page's frontmatter, a
    # cofounder's appears more often, and placeholders and log lines are noise.
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        (vault / "references").mkdir()
        (vault / "references" / "mail.md").write_text(
            '---\nsources: ["gmail:ada@engine.dev (inbox)"]\n---\n' + "filler\n" * 500
            + "See github.com/AdaL/notes and https://github.com/users/x\n")
        (vault / "journal.md").write_text(
            "Charles (charles@engine.dev) sent the deck.\ncc charles@engine.dev, user1@mail.com\n"
            "Example: you@example.com\nCall +44 20 7946 0958 (Ada's mobile)\n")
        (vault / "log.md").write_text("ingest github.com/Someone/repo\n")
        import os
        os.environ[host.OWNER_KEY] = "Ada Lovelace"
        try:
            assert host.owner_names(vault) == ["Ada Lovelace"]
            facts = host.contact_facts(host.vault_files(vault), host.owner_names(vault))
        finally:
            del os.environ[host.OWNER_KEY]
        values = [fact["value"] for fact in facts]
        # Owner-linked beats more frequent.
        assert values.index("ada@engine.dev") < values.index("charles@engine.dev"), values
        assert "charles@engine.dev" in values and "github.com/AdaL" in values, values
        assert not any(v in values for v in ("you@example.com", "user1@mail.com", "github.com/Someone", "github.com/users")), values
        assert "+44 20 7946 0958" in values, values

    # Verbatim guard: an email, phone or link the vault never wrote is dropped.
    contact_form = {"fields": [
        {"id": "f0", "label": "Your email", "type": "email"},
        {"id": "f1", "label": "GitHub profile", "type": "text"},
        {"id": "f2", "label": "Phone", "type": "tel"},
        {"id": "f3", "label": "Company", "type": "text"},
    ]}
    evidence = "gmail:ada@engine.dev\nhttps://github.com/AdaL\nmobile +44 20 7946 0958"
    kept = host.coerce_fills({"fills": [
        {"id": "f0", "value": "ada.lovelace@gmail.com"},
        {"id": "f1", "value": "https://github.com/adal/"},
        {"id": "f2", "value": "+44 (20) 7946-0958"},
        {"id": "f3", "value": "Analytical Engines"},
    ]}, contact_form, evidence)
    assert [f["id"] for f in kept] == ["f1", "f2", "f3"], kept


    # A hosted vault: the extension supplies the pages, and no local vault is read.
    def no_local_vault(name=None):
        raise AssertionError("a hosted fill must not resolve a local vault")

    prompts = []
    host.resolve_vault = no_local_vault
    host.run_claude = lambda prompt: (prompts.append(prompt) or '{"fills":[{"id":"f0","value":"ada@engine.dev",'
                                      '"confidence":0.9,"source":"_meta/profile.md"}]}', {"engine": "claude"})
    response = host.handle_fill({"type": "fill", "vault": "Work", "form": contact_form, "rankings": [["a.md", "gone.md"], ["b.md"]],
                                 "pages": {"a.md": "Plan", "b.md": "Ada's notes",
                                           "_meta/profile.md": "| name | Ada Lovelace | 0.9 |\n| email | ada@engine.dev | 0.9 |"}})
    assert response["ok"] and [f["value"] for f in response["fills"]] == ["ada@engine.dev"], response
    assert response["meta"]["sources"] == ["_meta/profile.md", "a.md", "b.md"], response["meta"]
    assert "Ada Lovelace" in prompts[0] and "ada@engine.dev (seen" in prompts[0], prompts[0]
    assert not response["hint"], response["hint"]


if __name__ == "__main__":
    test_all()
    print("ok")
