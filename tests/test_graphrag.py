"""Tests for the GraphRAG query index module."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki.graphrag import (
    build_index,
    classify_query,
    find_path,
    query,
    rank_candidates,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    v.mkdir()
    return v


def _page(vault: Path, name: str, *, title: str = "", summary: str = "",
          tags: list[str] | None = None, links: list[str] | None = None,
          tier: str = "supporting", category: str = "concepts") -> Path:
    lines = ["---", f"title: {title or name}"]
    if summary:
        lines.append(f"summary: {summary}")
    if tags:
        lines.append(f"tags: [{', '.join(tags)}]")
    lines.append(f"tier: {tier}")
    lines.append(f"category: {category}")
    lines.append("---")
    lines.append(f"# {title or name}")
    for lnk in (links or []):
        lines.append(f"[[{lnk}]]")
    p = vault / f"{name}.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def simple_vault(vault):
    _page(vault, "transformer", title="Transformer Architecture",
          summary="Self-attention mechanism for sequence modelling.",
          tags=["deep-learning", "nlp"], tier="core", links=["attention", "embedding"])
    _page(vault, "attention", title="Attention Mechanism",
          summary="Computes weighted sums over value vectors.",
          tags=["deep-learning"], links=["transformer"])
    _page(vault, "embedding", title="Word Embedding",
          summary="Dense vector representation of tokens.",
          tags=["nlp"])
    _page(vault, "python", title="Python",
          summary="General-purpose programming language.",
          tags=["programming"])
    return vault


# ---------------------------------------------------------------------------
# build_index
# ---------------------------------------------------------------------------

class TestBuildIndex:
    def test_returns_slugs(self, simple_vault):
        idx = build_index(simple_vault)
        assert "transformer" in idx
        assert "attention" in idx

    def test_reads_title(self, simple_vault):
        idx = build_index(simple_vault)
        assert idx["transformer"]["title"] == "Transformer Architecture"

    def test_reads_summary(self, simple_vault):
        idx = build_index(simple_vault)
        assert "Self-attention" in idx["transformer"]["summary"]

    def test_reads_tags(self, simple_vault):
        idx = build_index(simple_vault)
        assert "deep-learning" in idx["transformer"]["tags"]

    def test_reads_block_list_tags_as_last_frontmatter_key(self, vault):
        (vault / "block.md").write_text(
            "---\ntitle: block\ntags:\n  - alpha\n  - beta\n---\n# Block\n"
        )
        idx = build_index(vault)
        assert idx["block"]["tags"] == ["alpha", "beta"]

    def test_reads_tier(self, simple_vault):
        idx = build_index(simple_vault)
        assert idx["transformer"]["tier"] == "core"

    def test_out_links(self, simple_vault):
        idx = build_index(simple_vault)
        assert "attention" in idx["transformer"]["out_links"]

    def test_in_links_reverse(self, simple_vault):
        idx = build_index(simple_vault)
        assert "transformer" in idx["attention"]["in_links"]

    def test_empty_vault(self, vault):
        idx = build_index(vault)
        assert idx == {}

    def test_skips_raw_dir(self, vault):
        (vault / "_raw").mkdir()
        _page(vault / "_raw", "draft", title="Draft")
        idx = build_index(vault)
        assert "draft" not in idx

    def test_reads_folded_block_scalar_summary(self, vault):
        # Regression for #156: `summary: >-` puts the real text on the next
        # indented line(s), not on the `summary:` line itself.
        (vault / "folded.md").write_text(
            "---\n"
            "title: >-\n"
            "  Folded Title\n"
            "summary: >-\n"
            "  Some text that wraps\n"
            "  onto a second line.\n"
            "category: concepts\n"
            "---\n"
            "# Folded\n"
        )
        idx = build_index(vault)
        assert idx["folded"]["title"] == "Folded Title"
        assert idx["folded"]["summary"] == "Some text that wraps onto a second line."

    def test_reads_literal_block_scalar_summary(self, vault):
        (vault / "literal.md").write_text(
            "---\n"
            "title: Literal\n"
            "summary: |-\n"
            "  Literal block text.\n"
            "category: concepts\n"
            "---\n"
            "# Literal\n"
        )
        idx = build_index(vault)
        assert idx["literal"]["summary"] == "Literal block text."

    def test_drops_yaml_comments_and_keeps_inner_quotes(self, vault):
        (vault / "old.md").write_text(
            "---\n"
            "title: \"Call it 'X'\" # renamed\n"
            "summary: >- # folded\n"
            "  Wrapped text.\n"
            "valid_from: 2026-01-01 # launch\n"
            "valid_until: 2026-01-30 # reviewed\n"
            "superseded_by: \"[[new]]\" # replaced\n"
            "---\n"
        )
        page = build_index(vault)["old"]
        assert page["title"] == "Call it 'X'"
        assert page["summary"] == "Wrapped text."
        assert (page["valid_from"], page["valid_until"]) == ("2026-01-01", "2026-01-30")
        assert page["superseded_by"] == "new"

    def test_keeps_a_hash_in_an_unquoted_title_and_summary(self, vault):
        # Pages the Python client wrote before it used folded blocks.
        (vault / "issue-5.md").write_text("---\ntitle: Issue #5\nsummary: Fixes #5 in lint\n---\n")
        page = build_index(vault)["issue-5"]
        assert (page["title"], page["summary"]) == ("Issue #5", "Fixes #5 in lint")


# ---------------------------------------------------------------------------
# rank_candidates
# ---------------------------------------------------------------------------

class TestRankCandidates:
    def test_exact_title_match_scores_highest(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["transformer"])
        assert result[0]["slug"] == "transformer"

    def test_tag_match_included(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["nlp"])
        slugs = [r["slug"] for r in result]
        assert "transformer" in slugs or "embedding" in slugs

    def test_no_match_returns_empty(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["zzznomatch"])
        assert result == []

    def test_core_tier_boosted(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["deep-learning"])
        # transformer is tier:core; attention is tier:supporting — transformer should score higher
        transformer_score = next((r["score"] for r in result if r["slug"] == "transformer"), 0)
        attention_score = next((r["score"] for r in result if r["slug"] == "attention"), 0)
        assert transformer_score > attention_score

    def test_respects_top_n(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["deep-learning"], top_n=1)
        assert len(result) <= 1


# ---------------------------------------------------------------------------
# find_path
# ---------------------------------------------------------------------------

class TestFindPath:
    def test_direct_link(self, simple_vault):
        idx = build_index(simple_vault)
        path = find_path(idx, "transformer", "attention")
        assert path is not None
        assert "transformer" in path
        assert "attention" in path

    def test_same_node(self, simple_vault):
        idx = build_index(simple_vault)
        path = find_path(idx, "transformer", "transformer")
        assert path == ["transformer"]

    def test_unknown_node_returns_none(self, simple_vault):
        idx = build_index(simple_vault)
        path = find_path(idx, "transformer", "zzznone")
        assert path is None

    def test_multi_hop(self, vault):
        _page(vault, "a", links=["b"])
        _page(vault, "b", links=["c"])
        _page(vault, "c", links=[])
        idx = build_index(vault)
        path = find_path(idx, "a", "c")
        assert path is not None
        assert len(path) == 3

    def test_no_path_returns_none(self, vault):
        _page(vault, "x", links=[])
        _page(vault, "y", links=[])
        idx = build_index(vault)
        path = find_path(idx, "x", "y")
        assert path is None


# ---------------------------------------------------------------------------
# classify_query
# ---------------------------------------------------------------------------

class TestClassifyQuery:
    def test_direct_query(self):
        qt, terms = classify_query("What is a transformer?")
        assert qt == "direct"
        assert any("transformer" in t.lower() for t in terms)

    def test_path_query(self):
        qt, terms = classify_query("How is transformer connected to embedding?")
        assert qt == "path"
        assert len(terms) == 2

    def test_gap_query(self):
        qt, _ = classify_query("What do I not know about reinforcement learning?")
        assert qt == "gap"

    def test_list_query(self):
        qt, _ = classify_query("List all pages about deep learning")
        assert qt == "list"

    def test_stop_words_filtered(self):
        _, terms = classify_query("What is the difference?")
        assert "the" not in terms
        assert "is" not in terms

    def test_gap_query_strips_trailing_punctuation(self):
        # A trailing "?" used to survive on the gap path, leaving a term like
        # "mise?" that can never match a title, tag or summary.
        _, terms = classify_query("What don't I know about mise?")
        assert terms == ["mise"]

    def test_only_the_negated_form_is_a_gap_question(self):
        # "what do I know about X" is the plain lookup the wiki-query skill
        # documents; it used to fall down the gap branch.
        for q in ("What don't I know about mise?", "What do I not know about mise?",
                  "what gaps are there?", "what's missing?"):
            assert classify_query(q)[0] == "gap", q
        for q in ("What do I know about mise?", "what do I know about attention"):
            assert classify_query(q)[0] == "direct", q

    def test_list_query_strips_trailing_punctuation(self):
        _, terms = classify_query("List all pages about transformers?")
        assert "transformers" in terms
        assert not any(t.endswith("?") for t in terms)

    def test_gap_and_direct_agree_on_punctuation(self):
        # Both paths must yield the same term for the same subject.
        _, gap_terms = classify_query("What do I know about transformers?")
        _, direct_terms = classify_query("What is transformers?")
        assert "transformers" in gap_terms
        assert "transformers" in direct_terms


# ---------------------------------------------------------------------------
# query (integration)
# ---------------------------------------------------------------------------

class TestQuery:
    def test_returns_required_keys(self, simple_vault):
        result = query(simple_vault, "What is a transformer?")
        assert set(result.keys()) >= {"answer_type", "candidates", "path",
                                       "god_nodes_relevant", "should_read", "index_only"}

    def test_finds_exact_match(self, simple_vault):
        result = query(simple_vault, "transformer architecture")
        pages = [c["page"] for c in result["candidates"]]
        assert any("transformer" in p for p in pages)

    def test_path_query_populated(self, simple_vault):
        result = query(simple_vault, "How is transformer connected to embedding?")
        assert result["answer_type"] == "path"

    def test_index_only_on_exact_with_summary(self, simple_vault):
        result = query(simple_vault, "Transformer Architecture")
        # Title exact match + summary → index_only should be True
        assert result["index_only"] is True

    def test_should_read_empty_when_index_only(self, simple_vault):
        result = query(simple_vault, "Transformer Architecture")
        if result["index_only"]:
            assert result["should_read"] == []

    def test_empty_vault(self, vault):
        result = query(vault, "anything")
        assert result["candidates"] == []
        assert result["index_only"] is True

    def test_json_serialisable(self, simple_vault):
        result = query(simple_vault, "deep learning")
        json.dumps(result)

    def test_non_english_question_about_absent_topic_returns_no_candidates(self, simple_vault):
        # Regression for #191: short German function words ("ich", "über")
        # used to substring-match inside unrelated title words ("Architektur"),
        # scoring a page unrelated to the actual topic and flagging it
        # index_only — telling the agent it can answer without reading a page.
        result = query(simple_vault, "Was weiß ich über Kubernetes?")
        assert result["candidates"] == []
        assert result["index_only"] is False

    def test_mid_word_substring_does_not_match_title(self, simple_vault):
        idx = build_index(simple_vault)
        # "bed" sits mid-word inside "embedding" (em-BED-ding), not at a word
        # boundary. A bare substring check used to score this a title hit.
        result = rank_candidates(idx, ["bed"])
        assert result == []


# ---------------------------------------------------------------------------
# Aliases: a page answers to its other names
# ---------------------------------------------------------------------------

def _raw_page(vault: Path, name: str, front: str, body: str = "") -> None:
    (vault / f"{name}.md").write_text(f"---\n{front}\n---\n{body}\n", encoding="utf-8")


@pytest.fixture
def alias_vault(vault):
    _raw_page(vault, "retrieval-augmented-generation",
              "title: Retrieval Augmented Generation\naliases:\n  - RAG\n  - Grounded Answers\n"
              "summary: Fetch documents before answering.\ncategory: concepts",
              "[[vector-store]]")
    _page(vault, "vector-store", title="Vector Store", summary="Nearest neighbour lookup.",
          links=["prompt-caching", "retrieval-augmented-generation"])
    _page(vault, "prompt-caching", title="Prompt Caching", summary="Reuse a prefix.")
    return vault


class TestAliases:
    @pytest.mark.parametrize("front,expected", [
        ("aliases: [RAG, Grounded Answers]", ["RAG", "Grounded Answers"]),
        ("aliases: ['RAG', \"Grounded Answers\"]", ["RAG", "Grounded Answers"]),
        ("aliases:\n  - RAG\n  - Grounded Answers", ["RAG", "Grounded Answers"]),
        ("aliases:\n- RAG\n- Grounded Answers", ["RAG", "Grounded Answers"]),
        ("aliases: [\"RAG, naive\", Grounded Answers]", ["RAG, naive", "Grounded Answers"]),
        ("aliases: RAG", ["RAG"]),
        ("aliases: []", []),
        ("aliases:", []),
        ("aliases: null", []),
        ("tags: [llm]", []),
    ])
    def test_index_reads_aliases(self, vault, front, expected):
        _raw_page(vault, "p", f"title: P\n{front}")
        assert build_index(vault)["p"]["aliases"] == expected

    @pytest.mark.parametrize("question", ["RAG", "rag", "What is RAG?", "grounded answers"])
    def test_query_finds_page_by_alias(self, alias_vault, question):
        found = query(alias_vault, question)["candidates"]
        assert [c["page"] for c in found] == ["retrieval-augmented-generation.md"]
        assert found[0]["aliases"] == ["RAG", "Grounded Answers"]

    def test_exact_alias_outranks_partial_title(self, alias_vault):
        # A core page beats a partial match on the aliased one: only the exact name puts that one first.
        _page(alias_vault, "rag-evaluation", title="RAG Evaluation", summary="Scoring answers.", tier="core")
        found = query(alias_vault, "RAG")["candidates"]
        assert [c["page"] for c in found] == ["retrieval-augmented-generation.md", "rag-evaluation.md"]

    def test_merged_page_outranks_its_redirect_stub(self, alias_vault):
        # What wiki-dedup leaves behind: the old title is an alias of the page that
        # was kept, and an empty stub stays at the old path.
        _raw_page(alias_vault, "grounded-answers",
                  'title: Grounded Answers\nredirects_to: "[[retrieval-augmented-generation]]"\naliases: []')
        found = query(alias_vault, "Grounded Answers")["candidates"]
        assert found[0]["page"] == "retrieval-augmented-generation.md"

    def test_alias_kept_by_a_redirect_stub_names_the_merged_page(self, alias_vault):
        # wiki-dedup copies the old page's own aliases to the kept page and leaves them on the stub.
        _raw_page(alias_vault, "grounded-answers",
                  'title: Old Page\nredirects_to: "[[retrieval-augmented-generation]]"\naliases: [RAG]')
        _page(alias_vault, "rag-evaluation", title="RAG Evaluation", tier="core")
        for i in range(20):
            _page(alias_vault, f"run-{i}", title=f"Run {i}", links=["rag-evaluation"])
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"

    def test_alias_matches_at_word_starts_only(self, alias_vault):
        assert query(alias_vault, "swers")["candidates"] == []

    def test_path_question_accepts_an_alias(self, alias_vault):
        answer = query(alias_vault, "how is RAG connected to Prompt Caching?")
        assert answer["path"] == ["retrieval-augmented-generation.md", "vector-store.md", "prompt-caching.md"]

    def test_impact_question_accepts_an_alias(self, alias_vault):
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"
        assert graph["direct_dependents"] == ["vector-store"]

    def test_subject_prefers_the_exact_alias_over_a_partial_title(self, alias_vault):
        # A well-linked core page scores above an exact name in plain ranking.
        _page(alias_vault, "rag-evaluation", title="RAG Evaluation", tier="core",
              links=["vector-store", "prompt-caching", "retrieval-augmented-generation"])
        for i in range(20):
            _page(alias_vault, f"run-{i}", title=f"Run {i}", links=["rag-evaluation"])
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"

    def test_subject_prefers_the_page_titled_so(self, alias_vault):
        _page(alias_vault, "notes-2024", title="RAG", summary="The page called RAG.", tier="core")
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "notes-2024"

    def test_subject_with_a_shared_alias_falls_back_to_ranking(self, alias_vault):
        _raw_page(alias_vault, "a-rag-cloth", "title: Cleaning Cloth\naliases: [RAG]\ntier: peripheral")
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"

    def test_hub_is_relevant_by_its_alias(self, alias_vault):
        assert query(alias_vault, "RAG")["god_nodes_relevant"] == ["retrieval-augmented-generation.md"]

    def test_hub_match_does_not_span_title_and_tag(self, vault):
        _page(vault, "a", title="Vector", tags=["store"], links=["b"])
        _page(vault, "b", title="Other")
        assert query(vault, "what breaks if I delete vector store")["god_nodes_relevant"] == []

    def test_page_without_aliases_keeps_its_payload(self, simple_vault):
        assert all("aliases" not in c for c in query(simple_vault, "transformer")["candidates"])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class TestGraphQueryCLI:
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "obsidian_wiki.cli", *args],
            capture_output=True, text=True,
        )

    def test_outputs_json(self, simple_vault):
        proc = self._run("graph-query", str(simple_vault), "transformer")
        assert proc.returncode == 0
        data = json.loads(proc.stdout)
        assert "candidates" in data

    def test_pretty_flag(self, simple_vault):
        proc = self._run("graph-query", str(simple_vault), "transformer", "--pretty")
        assert proc.returncode == 0
        assert "\n  " in proc.stdout

    def test_missing_vault_exits_nonzero(self, tmp_path):
        proc = self._run("graph-query", str(tmp_path / "nope"), "anything")
        assert proc.returncode != 0


# ---------------------------------------------------------------------------
# Unified graph layer — bookkeeping files must not pollute the query graph
# ---------------------------------------------------------------------------

class TestBookkeepingExcluded:
    def test_index_log_hot_not_indexed(self, simple_vault):
        for name in ("index", "log", "hot", "_insights"):
            (simple_vault / f"{name}.md").write_text(
                "---\ntitle: %s\n---\n" % name
                + "\n".join(f"[[{p}]]" for p in ("transformer", "attention", "embedding", "python"))
            )
        idx = build_index(simple_vault)
        assert {"index", "log", "hot", "_insights"}.isdisjoint(idx)

    def test_path_does_not_route_through_index(self, simple_vault):
        """index.md links to everything; a path through it is meaningless."""
        (simple_vault / "index.md").write_text(
            "---\ntitle: Index\n---\n[[python]]\n[[embedding]]\n"
        )
        idx = build_index(simple_vault)
        path = find_path(idx, "python", "embedding")
        # python and embedding are genuinely disconnected without the index hub
        assert path is None or "index" not in path

    def test_real_path_still_found(self, simple_vault):
        idx = build_index(simple_vault)
        assert find_path(idx, "attention", "embedding") == ["attention", "transformer", "embedding"]

    def test_max_depth_respected(self, simple_vault):
        idx = build_index(simple_vault)
        assert find_path(idx, "attention", "embedding", max_depth=1) is None


# ---------------------------------------------------------------------------
# Structural intents
# ---------------------------------------------------------------------------

class TestStructuralClassification:
    @pytest.mark.parametrize("q,expected", [
        ("what breaks if I delete transformer", "impact"),
        ("what depends on transformer", "impact"),
        ("what links to attention", "impact"),
        ("blast radius of transformer", "impact"),
        ("which pages bridge my clusters", "bridges"),
        ("what would fragment my vault", "bridges"),
        ("what's central in my vault", "hubs"),
        ("show me the top hubs", "hubs"),
        ("what are my main topics", "hubs"),
        ("what clusters do I have", "clusters"),
        ("how is my wiki organised", "clusters"),
        ("show me surprising connections", "surprising"),
        ("any unexpected links?", "surprising"),
    ])
    def test_intent_detected(self, q, expected):
        assert classify_query(q)[0] == expected

    @pytest.mark.parametrize("q,expected", [
        ("how is transformer connected to embedding", "path"),
        ("what connects transformer and embedding", "path"),
        ("list all pages about nlp", "list"),
        ("what don't I know about attention", "gap"),
        ("what do I know about attention", "direct"),   # plain lookup, not a gap
        ("attention mechanism", "direct"),
    ])
    def test_existing_intents_unchanged(self, q, expected):
        assert classify_query(q)[0] == expected


class TestStructuralAnswers:
    def test_impact_lists_dependents(self, simple_vault):
        r = query(simple_vault, "what breaks if I delete transformer")
        g = r["graph"]
        assert r["answer_type"] == "impact" and r["index_only"] is True
        assert g["seed"] == "transformer"
        assert "attention" in g["direct_dependents"]

    def test_impact_unresolvable_falls_back(self, simple_vault):
        r = query(simple_vault, "what breaks if I delete zzz-nonexistent-qqq")
        assert r["answer_type"] == "direct"
        assert r["graph"] is None

    def test_hubs_ranked_by_degree(self, simple_vault):
        g = query(simple_vault, "what's central in my vault")["graph"]
        assert g["hubs"][0]["page"] == "transformer"
        assert "title" in g["hubs"][0]

    def test_bridges_have_betweenness(self, simple_vault):
        g = query(simple_vault, "which pages bridge my clusters")["graph"]
        assert all("betweenness" in b for b in g["bridges"])

    def test_clusters_have_cohesion(self, simple_vault):
        g = query(simple_vault, "what clusters do I have")["graph"]
        assert g["clusters"]
        for c in g["clusters"]:
            assert 0.0 <= c["cohesion"] <= 1.0
            assert isinstance(c["fragmented"], bool)

    def test_surprising_returns_list(self, simple_vault):
        g = query(simple_vault, "show me surprising connections")["graph"]
        assert isinstance(g["connections"], list)

    def test_non_structural_query_has_no_graph_payload(self, simple_vault):
        assert query(simple_vault, "attention mechanism")["graph"] is None
        assert query(simple_vault, "what don't I know about attention")["graph"] is None

    def test_structural_queries_need_no_page_reads(self, simple_vault):
        for q in ("what's central in my vault", "what clusters do I have",
                  "which pages bridge my clusters", "show me surprising connections"):
            r = query(simple_vault, q)
            assert r["index_only"] is True, q
            assert r["should_read"] == [], q


def test_query_scope_empty_vault_and_prefix_boundary(tmp_path):
    from obsidian_wiki.graphrag import query

    assert query(tmp_path, "x", path_prefix="a")["scope"] == {"path_prefix": "a", "searched": 0, "indexed": 0}
    for rel in ("projects/a/page.md", "projects/ab/page.md"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True)
        f.write_text("---\ntitle: Page\nsummary: page\n---\npage\n")
    out = query(tmp_path, "page", path_prefix="projects/a/")
    assert out["scope"] == {"path_prefix": "projects/a", "searched": 1, "indexed": 2}
    assert [c["page"] for c in out["candidates"]] == ["projects/a/page.md"]


def _scoped_vault(root):
    for rel, links in (("projects/acme/zebra.md", ""), ("other/hub.md", "[[other/x]] [[other/y]]"), ("other/x.md", ""), ("other/y.md", "")):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"---\ntitle: {f.stem}\nsummary: {f.stem} page\n---\n{f.stem} {links}\n")


def test_path_prefix_does_not_count_other_folders_as_historical(tmp_path):
    from obsidian_wiki.graphrag import query

    _scoped_vault(tmp_path)
    out = query(tmp_path, "zebra", path_prefix="projects/acme")
    assert out["scope"]["searched"] == 1
    assert out["temporal"]["excluded_historical"] == 0 and out["temporal"]["retrievable"] == 4


def test_path_prefix_keeps_structural_questions_inside_the_folder(tmp_path):
    from obsidian_wiki.graphrag import query

    _scoped_vault(tmp_path)
    out = query(tmp_path, "what are my top hubs", path_prefix="projects/acme")
    assert out["answer_type"] == "direct" and out["graph"] is None
    assert all(c["page"].startswith("projects/acme/") for c in out["candidates"])
    assert query(tmp_path, "what are my top hubs")["answer_type"] == "hubs"  # unscoped is unchanged


# ---------------------------------------------------------------------------
# Chinese, Japanese and Korean: no spaces between words
# ---------------------------------------------------------------------------

CJK_QUESTIONS = [
    ("快取", "kv-cache"),
    ("快取壓縮如何降低記憶體", "kv-cache"),
    ("Redis 快取是什麼？", "kv-cache"),
    ("怎麼做酸種麵包？", "bread"),
    ("カレーの作り方", "curry"),
    ("김치는 어떻게 만드나요", "kimchi"),
]


@pytest.mark.parametrize("question,expected", CJK_QUESTIONS)
def test_cjk_questions_find_the_page_in_both_search_paths(vault, question, expected):
    from obsidian_wiki.context_pack import load_pages, rank_pages

    _page(vault, "kv-cache", title="鍵值快取壓縮", summary="使用Redis壓縮快取以降低記憶體用量")
    _page(vault, "bread", title="酸種麵包", summary="如何製作酸種麵包")
    _page(vault, "curry", title="カレーのレシピ", summary="カレーの作り方をまとめたもの")
    _page(vault, "kimchi", title="김치 담그기", summary="배추 김치 만드는 방법")
    _page(vault, "other", title="Other", summary="Unrelated page")

    assert Path(query(vault, question)["candidates"][0]["page"]).stem == expected
    assert Path(rank_pages(load_pages(vault), question)[0][0].path).stem == expected


def test_latin_term_matches_right_after_a_cjk_character(vault):
    _page(vault, "a", title="使用Redis的筆記")
    _page(vault, "b", title="Predis client")
    assert [c["title"] for c in query(vault, "redis")["candidates"]] == ["使用Redis的筆記"]


def test_one_shared_cjk_word_does_not_claim_the_index_answers_it(vault):
    _page(vault, "a", title="注意力訓練", summary="專注練習")
    result = query(vault, "注意力機制的記憶體用量")
    assert result["candidates"] and result["index_only"] is False


def test_cjk_split_leaves_other_words_alone():
    from obsidian_wiki.vault import cjk_split

    assert cjk_split(["naïve", "C++", "GPT-4"]) == ["naïve", "C++", "GPT-4"]
    assert cjk_split(["kv快取壓縮"]) == ["kv", "快取壓縮", "快取", "取壓", "壓縮"]
