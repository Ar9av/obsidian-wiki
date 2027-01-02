"""GraphRAG query index for wiki-query.

Builds a compact in-memory index from vault page frontmatter and wikilinks,
then answers structural and factual queries against it without opening any
page bodies. Equivalent to graphify's "query the compiled graph instead of
raw files" — saves reading 10–50 pages for questions answerable from the
graph structure.

The agent calls:
  obsidian-wiki graph-query <vault> "<question>" [options]

And gets back a JSON response:
{
  "answer_type": "direct" | "path" | "list" | "gap",
  "candidates": [{"page": "...", "score": 0.N, "summary": "..."}, ...],
  "path": ["page-a", "page-b", "page-c"],   # multi-hop, if applicable
  "god_nodes_relevant": ["page", ...],        # hub pages related to query terms
  "should_read": ["page-a.md", "page-b.md"], # pages worth opening for full detail
  "index_only": true/false                    # true = answer is complete without page reads
}

The `should_read` list is the key output: it tells the agent exactly which pages
to open, replacing the current approach of opening 10+ pages speculatively.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable


# ---------------------------------------------------------------------------
# Index building
# ---------------------------------------------------------------------------

_FRONT_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
_CATEGORY_RE = re.compile(r"^category:\s*(\w+)", re.MULTILINE)
_TIER_RE = re.compile(r"^tier:\s*(\w+)", re.MULTILINE)
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+?)(?:[|#][^\]]*?)?\]\]")
# Local `.md` targets only: skip URLs (any `scheme:`) and require `.md` to end
# the path, before an optional `#anchor` or `"title"`.
_MD_LINK_RE = re.compile(
    r"\[.*?\]\((?![A-Za-z][A-Za-z0-9+.-]*:)([^)#\s]+\.md)(?:[#\s][^)]*)?\)"
)

from obsidian_wiki import clock  # noqa: E402
from obsidian_wiki.context_pack import _as_tuple, _frontmatter_values, _unquote, _without_yaml_comment  # noqa: E402
from obsidian_wiki.graph_analysis import (  # noqa: E402
    SKIP_DIRS,
    SKIP_ROOT_FILES,
    _node_for,
    _slug,
    frontmatter_tags,
    iter_pages,
    shortest_path,
)
from obsidian_wiki.links import PageIndex, strip_code  # noqa: E402
from obsidian_wiki.provenance import archive_wikilink_relpath  # noqa: E402
from obsidian_wiki.vault import BLOCK_SCALAR_RE, CJK_CHARS, CJK_RE, cjk_split, join_wrapped  # noqa: E402
from obsidian_wiki.temporal import is_current, parse_date, superseded_target  # noqa: E402

__all__ = ["SKIP_DIRS", "SKIP_ROOT_FILES", "build_index", "classify_query",
           "current_pages", "find_path", "query", "rank_candidates"]


def _extract_scalar(front: str, key: str) -> str:
    """Extract a YAML scalar frontmatter value, folding block scalars (>, |).

    Handles both `key: value` and the block-scalar form:
        key: >-
          wrapped
          text
    where the real value lives on subsequent indented lines, not on the
    `key:` line itself (see issue #156 — a naive same-line regex captures
    the `>-` indicator instead of the text).
    """
    lines = join_wrapped(front).splitlines()
    pattern = re.compile(rf"^{re.escape(key)}:\s*(.*)$")
    for i, line in enumerate(lines):
        m = pattern.match(line)
        if not m:
            continue
        rest = m.group(1).strip()
        # The client used to write `title: Issue #5` unquoted. Keep that text whole in
        # results; in any other value, and after a quoted one, ` #` starts a comment.
        if key not in ("title", "summary") or rest.startswith(('"', "'", ">", "|")):
            rest = _without_yaml_comment(rest)
        if not rest or BLOCK_SCALAR_RE.match(rest):
            block_lines = []
            for cont in lines[i + 1:]:
                if cont.strip() == "":
                    continue
                if re.match(r"^\s+\S", cont):
                    block_lines.append(cont.strip())
                else:
                    break
            return " ".join(block_lines).strip()
        return _unquote(rest)
    return ""


def build_index(vault: Path) -> dict[str, dict]:
    """Build a lightweight index dict from vault frontmatter and wikilinks.

    Returns:
        {slug: {title, aliases, tags, summary, category, tier, out_links, in_links, path}}
    """
    pages: dict[str, dict] = {}

    # Shared page selection — identical to graph_analysis, so `graph-query`
    # and `graph-analyse` always see the same graph. Notably this drops the
    # root index/log/hot bookkeeping files: index.md links to every page, so
    # including it made almost any two pages look 2 hops apart and produced
    # meaningless "A -> index -> B" paths.
    md_files = iter_pages(vault)
    rels = {page: page.relative_to(vault).as_posix() for page in md_files}
    page_index = PageIndex(rels.values())

    # First pass: collect all slugs and frontmatter
    for page in md_files:
        slug = page_index.id_for(rels[page])
        try:
            text = page.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        front_m = _FRONT_RE.match(text)
        front = front_m.group(1) if front_m else ""

        title = _extract_scalar(front, "title")

        tags = frontmatter_tags(front)

        summary = _extract_scalar(front, "summary")

        category = page.relative_to(vault).parent.as_posix()
        m = _CATEGORY_RE.search(front)
        if m:
            category = m.group(1).strip()

        tier = "supporting"
        m = _TIER_RE.search(front)
        if m:
            tier = m.group(1).strip()

        values = _frontmatter_values(front) if "aliases:" in front else {}
        aliases = [a for a in _as_tuple(values.get("aliases", ())) if a not in ("null", "~")]
        if values.get("redirects_to"):
            aliases = []  # a wiki-dedup stub: its names now belong to the page it points to

        pages[slug] = {
            "title": title or page.stem,
            "aliases": aliases,
            "tags": tags,
            "summary": summary,
            "category": category,
            "tier": tier,
            "path": page.relative_to(vault).as_posix(),
            # Event-time validity (see obsidian_wiki.temporal). Absent on every
            # page that doesn't opt in, which `is_current` reads as "current".
            "valid_from": _extract_scalar(front, "valid_from"),
            "valid_until": _extract_scalar(front, "valid_until"),
            "superseded_by": superseded_target(_extract_scalar(front, "superseded_by")),
            "out_links": [],
            "in_links": [],
        }

    # Second pass: extract wikilinks
    known = set(pages.keys())
    for page in md_files:
        slug = page_index.id_for(rels[page])
        if slug not in pages:
            continue
        try:
            text = strip_code(page.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue

        for link in _WIKILINK_RE.findall(text):
            if archive_wikilink_relpath(vault, link) is not None:
                continue
            target = page_index.resolve(link, rels[page])
            if target and target != slug and target in known:
                pages[slug]["out_links"].append(target)
                pages[target]["in_links"].append(slug)

        for href in _MD_LINK_RE.findall(text):
            if archive_wikilink_relpath(vault, href) is not None:
                continue
            target = page_index.resolve(href, rels[page])
            if target and target != slug and target in known:
                pages[slug]["out_links"].append(target)
                pages[target]["in_links"].append(slug)

    return pages


# ---------------------------------------------------------------------------
# Scoring / ranking
# ---------------------------------------------------------------------------

_TIER_WEIGHT = {"core": 1.3, "supporting": 1.0, "peripheral": 0.7}


def _score(slug: str, entry: dict, terms: list[str], pairs: frozenset[str] = frozenset()) -> float:
    """`pairs` are the terms cut from a longer CJK run. They count half, since one word yields several."""
    score = 0.0
    # An alias is another title for the page, so it weighs the same as one.
    names_lower = [name.lower() for name in (entry["title"], *entry["aliases"])]
    summary_lower = entry["summary"].lower()
    tags_lower = [t.lower() for t in entry["tags"]]
    for term in terms:
        t = term.lower()
        # Prefix word-boundary match: `\b{t}` rather than a bare substring, so
        # a short function word ("ich", "den") can't hit inside an unrelated
        # longer word ("tatsächlich", "Herausfinden"). Prefix (not `\bt\b`) is
        # kept so inflected/plural forms ("Tags" vs "tag") still match.
        # CJK text has no boundaries between words, so a CJK term matches
        # anywhere and a Latin one may also start right after a CJK character.
        prefix = "" if CJK_RE.match(t) else rf"(?:\b|(?<=[{CJK_CHARS}]))"
        pattern = re.compile(prefix + re.escape(t))
        weight = 0.5 if term in pairs else 1.0
        if t == slug or t in names_lower:
            score += 10.0 * weight
        elif any(pattern.search(name) for name in names_lower):
            score += 6.0 * weight
        elif any(pattern.search(tag) for tag in tags_lower):
            score += 4.0 * weight
        elif pattern.search(summary_lower):
            score += 2.0 * weight

    if score > 0:
        # Degree bonus only when at least one term matched — prevents degree
        # noise from surfacing irrelevant pages
        degree = len(entry["in_links"]) + len(entry["out_links"])
        score += min(degree * 0.1, 2.0)
        score *= _TIER_WEIGHT.get(entry.get("tier", "supporting"), 1.0)
    return score


def current_pages(index: dict[str, dict], as_of: Any = None) -> dict[str, dict]:
    """The subset of `index` whose claims held at `as_of` (default today).

    Only *retrieval* is filtered. The graph itself keeps every page, because
    the structural intents (`impact`, `bridges`, `hubs`, `clusters`) ask about
    the shape of the vault, and that shape is not a function of what is true
    today — deleting a page still breaks the historical pages that link to it.
    """
    when = parse_date(as_of) if isinstance(as_of, str) else as_of
    return {slug: entry for slug, entry in index.items() if is_current(entry, when)}


def _scored(index: dict[str, dict], terms: list[str]) -> list[dict]:
    """Every page in `index` with its word-match score, unsorted."""
    runs = {run for term in terms for run in CJK_RE.findall(term)}
    terms = cjk_split(terms)
    pairs = frozenset(t for t in terms if CJK_RE.match(t) and t not in runs)
    return [
        {
            "slug": slug,
            "page": entry["path"],
            "title": entry["title"],
            "score": _score(slug, entry, terms, pairs),
            "summary": entry["summary"],
            "tier": entry["tier"],
            "in_degree": len(entry["in_links"]),
        }
        for slug, entry in index.items()
    ]


def rank_candidates(
    index: dict[str, dict],
    terms: list[str],
    top_n: int = 8,
) -> list[dict]:
    scored = _scored(index, terms)
    scored.sort(key=lambda x: (-x["score"], -x["in_degree"]))
    return [c for c in scored[:top_n] if c["score"] > 0]


# ---------------------------------------------------------------------------
# Multi-hop path finding (BFS)
# ---------------------------------------------------------------------------

def find_path(
    index: dict[str, dict],
    source_slug: str,
    target_slug: str,
    max_depth: int = 4,
) -> list[str] | None:
    """Shortest wikilink path from source to target (undirected).

    Delegates to `graph_analysis.shortest_path` so there is exactly one BFS
    implementation in the codebase; `max_depth` bounds the result length.
    """
    if source_slug not in index or target_slug not in index:
        return None
    outgoing = {slug: list(entry["out_links"]) for slug, entry in index.items()}
    path = shortest_path(outgoing, source_slug, target_slug)
    if path is None or len(path) - 1 > max_depth:
        return None
    return path


# ---------------------------------------------------------------------------
# Query classification
# ---------------------------------------------------------------------------

_PATH_PATTERNS = re.compile(
    r"how (?:is|are|does) (.+?) (?:connected|related|linked) to (.+?)[\?]?$"
    r"|trace (?:the )?(?:chain|path) from (.+?) to (.+?)[\?]?$"
    r"|what connects (.+?) (?:to|and) (.+?)[\?]?$",
    re.IGNORECASE,
)

# Only the NEGATED forms are gap questions. "what do I know about X" is the
# canonical plain lookup (it's the phrasing the wiki-query skill documents), and
# an earlier `(?:do|don'?t) I (?:not )?know` matched it too, sending ordinary
# retrieval down the gap branch.
_GAP_PATTERNS = re.compile(
    r"what don'?t I know about|what do I not know about"
    r"|what.?s missing|what gaps|open questions",
    re.IGNORECASE,
)

#: Prefix stripped off a gap question before its terms are extracted.
_GAP_PREFIX_RE = re.compile(
    r"what (?:do|don'?t) I (?:not )?know about|what.?s missing", re.IGNORECASE
)

_LIST_PATTERNS = re.compile(
    r"(?:list|show|find|give me) (?:all|every|pages about)",
    re.IGNORECASE,
)

# --- Structural intents ----------------------------------------------------
# Questions about the SHAPE of the vault. Each maps to one graph algorithm.
# Only `bridges` needs betweenness (the one expensive metric), so the rest
# stay as cheap as an ordinary lookup.

#: "what breaks if I delete X" / "what depends on X" -> incoming blast radius
_IMPACT_PATTERNS = re.compile(
    r"what (?:would )?breaks?(?: if I (?:delete|remove|rename))?\s+(.+?)[\?]?$"
    r"|what (?:pages? )?(?:depends?|relies) on\s+(.+?)[\?]?$"
    r"|(?:the )?blast radius (?:of|for)\s+(.+?)[\?]?$"
    r"|what (?:links|points) to\s+(.+?)[\?]?$"
    r"|what(?:'s| is) affected by\s+(.+?)[\?]?$",
    re.IGNORECASE,
)

#: highest betweenness — the pages holding the graph together
_BRIDGE_PATTERNS = re.compile(
    r"bridge pages?|which pages? bridge|what bridges"
    r"|would (?:fragment|split|disconnect)|load.bearing|cross.commun\w+|cut vertex|articulation",
    re.IGNORECASE,
)

#: highest degree — the anchor concepts
_HUB_PATTERNS = re.compile(
    r"what(?:'s| is) central|most connected|most.linked|top hubs?|hub pages?"
    r"|god nodes?|anchor pages?|most important pages?|what are my (?:main|core) (?:topics|concepts)",
    re.IGNORECASE,
)

#: community detection + cohesion
_CLUSTER_PATTERNS = re.compile(
    r"what clusters|what communit\w+|how is my (?:vault|wiki) (?:organi[sz]ed|structured)"
    r"|cluster cohesion|fragmented (?:clusters?|topics?)|vault structure",
    re.IGNORECASE,
)

#: cross-community edges ranked by unexpectedness
_SURPRISE_PATTERNS = re.compile(
    r"surprising connections?|unexpected (?:links?|connections?)|non.obvious (?:links?|connections?)",
    re.IGNORECASE,
)

_STRUCTURAL = (
    ("impact", _IMPACT_PATTERNS),
    ("bridges", _BRIDGE_PATTERNS),
    ("hubs", _HUB_PATTERNS),
    ("clusters", _CLUSTER_PATTERNS),
    ("surprising", _SURPRISE_PATTERNS),
)


# Trailing punctuation to strip off extracted terms. A question mark left on a
# token means it can never match a title, tag or summary.
_TERM_PUNCT = "?,.'\""

# Function words dropped from the "direct" fallback query terms. English is the
# primary vault language, but German/French/Spanish words are common enough in
# mixed-language questions that leaving them in feeds noise straight into
# `_score()` (a short function word can prefix-match inside an unrelated
# longer word). Not exhaustive — vault-language-aware stop words are future
# work — just enough to cover the common short pronouns/articles/prepositions.
_STOP_WORDS = {
    "what", "the", "a", "an", "is", "are", "how", "does", "do", "in", "of",
    "to", "for", "and", "or",
    # German
    "was", "wie", "ich", "der", "die", "das", "den", "dem", "des", "ein",
    "eine", "einer", "einem", "einen", "ist", "sind", "über", "und", "oder",
    "für", "auf", "mit", "im",
    # French
    "que", "qui", "quoi", "comment", "le", "la", "les", "un", "une", "des",
    "est", "sont", "sur", "pour", "et", "ou", "dans",
    # Spanish
    "qué", "que", "cómo", "el", "la", "los", "las", "un", "una", "es", "son",
    "para", "por", "en", "sobre",
}


def _split_terms(text: str) -> list[str]:
    """Split on whitespace, strip surrounding punctuation, drop empties."""
    return [t for t in (w.strip(_TERM_PUNCT) for w in text.split()) if t]


def classify_query(question: str) -> tuple[str, list[str]]:
    """Return (answer_type, extracted_terms).

    answer_type: "path" | "impact" | "bridges" | "hubs" | "clusters"
                 | "surprising" | "gap" | "list" | "direct"
    """
    m = _PATH_PATTERNS.search(question)
    if m:
        groups = [g for g in m.groups() if g]
        terms = groups[:2] if len(groups) >= 2 else [question]
        return "path", terms

    for name, pattern in _STRUCTURAL:
        sm = pattern.search(question)
        if sm:
            captured = [g for g in sm.groups() if g]
            if name == "impact" and not captured:
                continue  # "what breaks" with no subject isn't an impact query
            return name, (captured[:1] if captured else [])

    if _GAP_PATTERNS.search(question):
        # Extract what the gap is about
        terms = _split_terms(_GAP_PREFIX_RE.sub("", question))
        return "gap", terms

    if _LIST_PATTERNS.search(question):
        terms = _split_terms(re.sub(r"(?:list|show|find|give me) (?:all|every|pages about)", "", question, flags=re.IGNORECASE))
        return "list", terms

    # Default: extract meaningful terms (drop stop words)
    terms = [w.strip(_TERM_PUNCT) for w in question.split() if w.lower().strip(_TERM_PUNCT) not in _STOP_WORDS and (len(w) > 2 or CJK_RE.search(w))]
    return "direct", terms


# ---------------------------------------------------------------------------
# Structural answers (graph shape, not page content)
# ---------------------------------------------------------------------------

def _outgoing_from_index(index: dict[str, dict]) -> dict[str, list[str]]:
    return {slug: list(entry["out_links"]) for slug, entry in index.items()}


def _page_named(index: dict[str, dict], name: str) -> str | None:
    """The one page titled `name`, else the one page with that alias. None when several share it."""
    wanted = name.casefold()
    for names in (lambda e: [e["title"]], lambda e: e["aliases"]):
        hits = [slug for slug, entry in index.items() if wanted in (n.casefold() for n in names(entry))]
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def _resolve_page(index: dict[str, dict], term: str) -> str | None:
    """Resolve a free-text page reference to a slug: file name, title, alias, then ranking."""
    bare = term.strip().strip("`\"'.,")
    for candidate in (term, bare):
        slug = _node_for(index, candidate)
        if slug in index:
            return slug
    named = _page_named(index, bare)
    if named:
        return named
    cands = rank_candidates(index, [term], top_n=1)
    return cands[0]["slug"] if cands else None


def _structural_answer(
    vault: Path,
    index: dict[str, dict],
    answer_type: str,
    terms: list[str],
    top_n: int,
) -> dict[str, Any] | None:
    """Answer a question about the shape of the graph.

    Returns None when the question named a page that can't be resolved, so the
    caller can fall back to ordinary retrieval.
    """
    from obsidian_wiki import graph_analysis as ga

    outgoing = _outgoing_from_index(index)

    if answer_type == "impact":
        if not terms:
            return None
        seed = _resolve_page(index, terms[0])
        if seed is None:
            return None
        hits = ga.neighborhood(outgoing, seed, depth=2, direction="in")
        direct = [h["page"] for h in hits if h["depth"] == 1]
        return {
            "intent": "impact",
            "seed": seed,
            "direct_dependents": direct,
            "transitive_dependents": [h["page"] for h in hits if h["depth"] == 2],
            "total": len(hits),
            "note": (
                f"{len(direct)} pages link directly to `{seed}`, "
                f"{len(hits)} within 2 incoming hops (excluding `{seed}` itself)."
            ),
        }

    if answer_type == "bridges":
        # The only intent that needs betweenness — cached on disk by topology.
        communities = ga.detect_communities(outgoing)
        communities.sort(key=lambda c: -len(c))
        bridges = ga.bridge_pages(outgoing, communities, top_n=min(top_n, 10), vault=vault)
        labels = _community_labels(index, communities)
        for b in bridges:
            b["label"] = labels.get(b["community"], "")
            b["connects_labels"] = [labels.get(c, str(c)) for c in b["connects"]]
        return {
            "intent": "bridges",
            "bridges": bridges,
            "note": "Ranked by betweenness centrality — removing a high scorer fragments the vault.",
        }

    if answer_type == "hubs":
        gods = ga.god_nodes(outgoing, top_n=min(top_n, 10))
        for g in gods:
            g["title"] = index.get(g["page"], {}).get("title", g["page"])
        return {
            "intent": "hubs",
            "hubs": gods,
            "note": "Ranked by total degree (incoming + outgoing wikilinks).",
        }

    if answer_type == "clusters":
        communities = ga.detect_communities(outgoing)
        communities.sort(key=lambda c: -len(c))
        labels = _community_labels(index, communities)
        out = []
        for i, comm in enumerate(communities):
            cohesion = ga.cohesion_score(outgoing, comm)
            out.append({
                "id": i,
                "label": labels.get(i, f"cluster-{i}"),
                "size": len(comm),
                "cohesion": cohesion,
                "fragmented": bool(cohesion < 0.15 and len(comm) >= 5),
                "pages": sorted(comm)[:12],
            })
        return {
            "intent": "clusters",
            "clusters": out,
            "note": "cohesion = actual links / possible links inside the cluster; < 0.15 with 5+ pages is fragmented.",
        }

    if answer_type == "surprising":
        communities = ga.detect_communities(outgoing)
        communities.sort(key=lambda c: -len(c))
        labels = _community_labels(index, communities)
        items = ga.surprising_connections(outgoing, communities, top_n=min(top_n, 10))
        node_comm = {n: i for i, c in enumerate(communities) for n in c}
        for it in items:
            it["source_cluster"] = labels.get(node_comm.get(it["source"]), "")
            it["target_cluster"] = labels.get(node_comm.get(it["target"]), "")
        return {
            "intent": "surprising",
            "connections": items,
            "note": "Cross-cluster links, rarest first; one per cluster pair before any pair repeats.",
        }

    return None


def _community_labels(index: dict[str, dict], communities: list[set[str]]) -> dict[int, str]:
    """Label each community by its most common tag, kept unique."""
    labels: dict[int, str] = {}
    taken: set[str] = set()
    for i, comm in enumerate(communities):
        freq: dict[str, int] = {}
        for slug in comm:
            for tag in index.get(slug, {}).get("tags", []):
                if not tag.startswith("visibility/"):
                    freq[tag] = freq.get(tag, 0) + 1
        if freq:
            ranked = sorted(freq, key=lambda t: (-freq[t], t))
            label = ranked[0]
            if label in taken:
                label = next(
                    (f"{ranked[0]}/{a}" for a in ranked[1:] if f"{ranked[0]}/{a}" not in taken),
                    f"{ranked[0]}/{sorted(comm)[0]}",
                )
        else:
            label = f"cluster-{i}"
        labels[i] = label
        taken.add(label)
    return labels


# ---------------------------------------------------------------------------
# Main query entry point
# ---------------------------------------------------------------------------

def _temporal_fields(entry: dict) -> dict[str, str]:
    """Event-time fields for a candidate, omitted entirely when unset.

    Keeping them out of the payload when a page doesn't use them means the
    `graph-query` JSON is byte-identical to before on a vault that hasn't
    opted in, and an agent only ever sees a `superseded_by` that exists.
    """
    return {
        key: entry[key]
        for key in ("valid_from", "valid_until", "superseded_by")
        if entry.get(key)
    }


def query(
    vault: Path,
    question: str,
    *,
    top_n: int = 8,
    max_should_read: int = 3,
    as_of: Any = None,
    include_historical: bool = False,
    path_prefix: str = "",
    ranker: Callable[[str, set[str]], list[str] | None] | None = None,
) -> dict[str, Any]:
    """Answer `question` from the vault index.

    `ranker(prefix, paths)` may replace the word ranking: it gets the pages this
    query could return and gives page paths back, best first, or None to keep the
    built-in ranking. It only orders: a path outside `paths` is dropped.
    """
    index = build_index(vault)
    prefix = path_prefix.strip().strip("/")
    if not index:
        return {
            "scope": {"path_prefix": prefix or None, "searched": 0, "indexed": 0},
            "answer_type": "direct",
            "candidates": [],
            "path": [],
            "god_nodes_relevant": [],
            "should_read": [],
            "index_only": True,
            "temporal": {
                "as_of": None,
                "include_historical": include_historical,
                "retrievable": 0,
                "excluded_historical": 0,
            },
            "note": "Vault appears empty.",
        }

    answer_type, terms = classify_query(question)
    # Hubs, bridges, impact and path questions walk the whole graph, so with a folder
    # scope they would hand back pages from outside it. Scoped queries are ranked search only.
    if prefix and answer_type != "direct":
        answer_type = "direct"

    # Event-time filter. Pages whose claims no longer hold drop out of
    # retrieval but stay in the graph, so nothing is lost and `--as-of` can
    # bring them back. `parse_date` raises on a malformed `as_of`, which is
    # the caller's typo and should not be swallowed.
    # Default "today" follows the vault calendar, while the reported `as_of`
    # stays null unless the caller supplied a date.
    as_of_date = parse_date(as_of) if isinstance(as_of, str) else as_of
    when = as_of_date
    if when is None and not include_historical:
        try:
            tz = clock.wiki_timezone(vault)
        except clock.TimezoneError:
            tz = None  # a typo'd `timezone:` is lint's to report; retrieval keeps answering on UTC
        when = parse_date(clock.today(tz))
    current = index if include_historical else current_pages(index, when)
    # The temporal counts describe the whole vault; the folder scope narrows only what is ranked.
    temporal = {
        "as_of": as_of_date.isoformat() if as_of_date else None,
        "include_historical": include_historical,
        "retrievable": len(current),
        "excluded_historical": len(index) - len(current),
    }
    retrievable = current
    if prefix:  # a folder, matched on a path boundary so `projects/a` never matches `projects/ab`
        retrievable = {s: e for s, e in current.items() if e["path"] == prefix or e["path"].startswith(prefix + "/")}

    # God nodes relevant to the query. Degree comes from the whole graph (a
    # hub is a hub regardless of what is current), the emitted list does not.
    degree = {s: len(e["in_links"]) + len(e["out_links"]) for s, e in index.items()}
    god_slugs = sorted(degree, key=lambda s: -degree[s])[:10]
    term_set = {t.lower() for t in cjk_split(terms)}
    god_relevant = [
        index[s]["path"] for s in god_slugs
        if s in retrievable
        and any(
            any(t in name.lower() for name in (index[s]["title"], *index[s]["aliases"]))
            or t in " ".join(index[s]["tags"]).lower()
            for t in term_set
        )
    ][:5]

    path_result: list[str] = []
    if answer_type == "path" and len(terms) >= 2:
        src_slug = _resolve_page(index, terms[0])
        tgt_slug = _resolve_page(index, terms[1])
        raw_path = find_path(index, src_slug, tgt_slug) if src_slug and tgt_slug else None
        if raw_path:
            path_result = [index[s]["path"] for s in raw_path if s in index]

    # --- Structural intents ------------------------------------------------
    # Answered entirely from the graph, so `index_only` is true and the agent
    # never opens a page. Everything here is cheap except `bridges`, which
    # needs betweenness and therefore goes through the on-disk cache.
    graph_answer: dict[str, Any] | None = None
    if answer_type in ("impact", "bridges", "hubs", "clusters", "surprising"):
        graph_answer = _structural_answer(vault, index, answer_type, terms, top_n)
        if graph_answer is None:
            answer_type = "direct"   # couldn't resolve the subject — fall back

    ranked = None
    if ranker is not None and graph_answer is None:  # a structural answer is complete; nothing to rank
        ranked = ranker(prefix, {e["path"] for e in retrievable.values()})
    if ranked is None:
        candidates = rank_candidates(retrievable, terms, top_n=top_n)
    else:
        # Scored as usual, zeros included, so the reply keeps its shape; the order is the ranker's.
        by_path = {c["page"]: c for c in _scored(retrievable, terms)}
        candidates = [by_path[p] for p in dict.fromkeys(ranked) if p in by_path][:top_n]

    # Decide whether page reads are needed
    top_candidate = candidates[0] if candidates else None
    index_only = False
    # The scores say nothing about a ranker's order, so they can't vouch for its top hit.
    if ranked is None and top_candidate and top_candidate["score"] >= 10.0 and top_candidate["summary"]:
        # A high absolute score alone isn't enough evidence: on a well-linked
        # page even noise terms can clear 10.0 via the degree bonus and tier
        # weight. Require the top candidate to also clearly lead the runner-up
        # — a real topical hit does; noise scores cluster together.
        runner_up = candidates[1]["score"] if len(candidates) > 1 else 0.0
        if runner_up == 0.0 or top_candidate["score"] >= 2 * runner_up:
            index_only = True  # Exact title match with a summary — likely answerable from index
    if graph_answer is not None:
        index_only = True  # structural answers are complete without page reads

    should_read = [c["page"] for c in candidates[:max_should_read] if not index_only]
    if path_result and not index_only:
        # Add path pages to should_read, deduplicated
        for p in path_result:
            if p not in should_read:
                should_read.append(p)
        should_read = should_read[:max_should_read + 2]

    return {
        # What this answer searched, so an agent can tell "nothing there" from "looked in the wrong place".
        "scope": {"path_prefix": prefix or None, "searched": len(retrievable), "indexed": len(index)},
        "answer_type": answer_type,
        "candidates": [
            {
                "page": c["page"],
                "title": c["title"],
                # Says why the page came back when the question used its other name.
                **({"aliases": index[c["slug"]]["aliases"]} if index[c["slug"]]["aliases"] else {}),
                "score": round(c["score"], 2),
                "summary": c["summary"],
                "tier": c["tier"],
                **_temporal_fields(index[c["slug"]]),
            }
            for c in candidates
        ],
        "path": path_result,
        "god_nodes_relevant": god_relevant,
        "should_read": should_read,
        "index_only": index_only,
        "graph": graph_answer,
        "temporal": temporal,
        "stats": {
            "indexed_pages": len(index),
            "query_terms": terms,
        },
    }
