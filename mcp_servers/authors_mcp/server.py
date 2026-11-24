"""authors-mcp: read-only scholarly data (experts, co-authors, affiliations).

Run standalone:  python -m mcp_servers.authors_mcp.server   (stdio transport)
Error contract: messages start with TRANSIENT: (safe to retry) or
NOT_FOUND:/INVALID:/PERMANENT: (do not retry).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import connect  # noqa: E402
from app.schemas import (  # noqa: E402
    AffiliationsResult, Affiliation, AuthorRecord, CoauthorLink, CoauthorsResult, ComponentScoresResult, ExpertHit,
    FindAuthorsResult, LinkedRecord, LinkedRecordsResult, MatchedWork, RecentSimilarPapersResult,
    SearchExpertsResult,
)
from app.text import name_forms_compatible, name_key  # noqa: E402
from mcp_servers.faults import inject  # noqa: E402

logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
mcp = MCPServer("authors-mcp", instructions="Scholarly author data: expertise search, co-authorship, affiliations.",
                log_level="WARNING")

_index = None  # ExpertiseIndex, built on the first search (scikit-learn is imported only then)
_index_lock = threading.Lock()


def _db() -> sqlite3.Connection:
    path = get_settings().db_path
    if not Path(path).exists():
        raise ToolError(f"PERMANENT: database not found at {path}")
    return connect(path)


def _get_index():
    """Build the expertise index on first use. Lookups (vetting, re-checks) never pay for scikit-learn.

    With RG_INDEX_CACHE=1 the index is saved next to the database and reused while the indexed content is
    unchanged (the evaluation uses this; each run starts its own server process)."""
    global _index
    with _index_lock:
        if _index is None:
            from mcp_servers.authors_mcp.expertise import ExpertiseIndex, cached_index
            conn = _db()
            try:
                if os.environ.get("RG_INDEX_CACHE") == "1":
                    _index = cached_index(conn, Path(str(get_settings().db_path) + ".expertise-index.pkl"))
                else:
                    _index = ExpertiseIndex(conn)
            finally:
                conn.close()
        return _index


def _require_author(conn: sqlite3.Connection, author_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM authors WHERE id = ?", (author_id,)).fetchone()
    if row is None:
        raise ToolError(f"NOT_FOUND: author {author_id}")
    return row


@mcp.tool()
def search_experts(query: str, top_k: int = 25, exclude_ids: list[str] | None = None,
                   method: str = "hybrid") -> SearchExpertsResult:
    """Rank authors by expertise for a manuscript query (hybrid TF-IDF + BM25 with RRF).
    Each hit cites the author's best-matching papers."""
    inject("search_experts")
    if not 1 <= top_k <= 200:
        raise ToolError("INVALID: top_k must be between 1 and 200")
    if method not in ("hybrid", "tfidf", "bm25"):
        raise ToolError("INVALID: method must be hybrid, tfidf or bm25")
    hits = _get_index().search(query, top_k, set(exclude_ids or []), method)
    return SearchExpertsResult(method=method, hits=[
        ExpertHit(author_id=h.author_id, name=h.name, score=h.score, rank=h.rank,
                  matched_works=[MatchedWork(**w) for w in h.matched_works]) for h in hits])


@mcp.tool()
def score_components(components: list[str], author_ids: list[str]) -> ComponentScoresResult:
    """Score each author 0-100 on each manuscript component (method, application, ...) from their own recent
    papers, with the papers each score rests on. 100 = as strong as the top 1% of authors for that component."""
    inject("score_components")
    comps = [c.strip() for c in components if c and c.strip()]
    if not comps or len(comps) > 8 or any(len(c) > 60 for c in comps):
        raise ToolError("INVALID: give 1-8 components of at most 60 characters")
    if len(author_ids) > 200:
        raise ToolError("INVALID: at most 200 authors")
    from mcp_servers.authors_mcp.expertise import component_scores
    return ComponentScoresResult.model_validate(component_scores(_get_index(), comps, list(author_ids)))


@mcp.tool()
def get_recent_similar_papers(author_ids: list[str], query: str, since_year: int,
                              min_similarity: float = 0.6) -> RecentSimilarPapersResult:
    """For each author, their papers published from since_year on that are very similar to the query (the
    manuscript text): TF-IDF cosine >= min_similarity, the same score the expertise search uses. With DOI."""
    inject("get_recent_similar_papers")
    if not 0 <= min_similarity <= 1:
        raise ToolError("INVALID: min_similarity must be between 0 and 1")
    if len(author_ids) > 300:
        raise ToolError("INVALID: at most 300 authors")
    if not query or not query.strip():
        raise ToolError("INVALID: give the manuscript text as query")
    from mcp_servers.authors_mcp.expertise import recent_similar_papers
    found = recent_similar_papers(_get_index(), query[:8000], list(author_ids), since_year, min_similarity)
    wids = sorted({p["work_id"] for ps in found.values() for p in ps})
    dois: dict[str, str] = {}
    if wids:
        conn = _db()
        try:
            for i in range(0, len(wids), 500):
                chunk = wids[i:i + 500]
                dois.update(conn.execute(f"SELECT id, doi FROM works WHERE id IN ({','.join('?' * len(chunk))})",
                                         chunk).fetchall())
        finally:
            conn.close()
    return RecentSimilarPapersResult(since_year=since_year, min_similarity=min_similarity, authors=[
        {"author_id": a, "papers": [{**p, "doi": dois.get(p["work_id"])} for p in ps]} for a, ps in found.items()])


@mcp.tool()
def find_authors(name: str | None = None, email: str | None = None, orcid: str | None = None) -> FindAuthorsResult:
    """Resolve a person to author records. Tries ORCID, then email, then exact normalised name.
    Several matches means the identity is ambiguous."""
    inject("find_authors")
    if not (name or email or orcid):
        raise ToolError("INVALID: give at least one of name, email, orcid")
    conn = _db()
    try:
        for field, value, sql in (
            ("orcid", orcid, "SELECT * FROM authors WHERE orcid = ?"),
            ("email", email.lower() if email else None, "SELECT * FROM authors WHERE lower(email) = ?"),
            ("name", name_key(name) if name else None, "SELECT * FROM authors WHERE name_key = ?"),
        ):
            if value:
                rows = conn.execute(sql, (value,)).fetchall()
                if rows:
                    return FindAuthorsResult(matched_on=field, matches=[_record(conn, r) for r in rows])
        return FindAuthorsResult(matched_on=None, matches=[])
    finally:
        conn.close()


@mcp.tool()
def find_name_variants(name: str) -> FindAuthorsResult:
    """Author records whose name is a different form of `name`: initials ("M. Okafor"), another word order.
    Use only after exact lookups failed, and confirm a match with independent evidence before trusting it."""
    inject("find_name_variants")
    key = name_key(name or "")
    if not key:
        raise ToolError("INVALID: give a name")
    conn = _db()
    try:
        seen, matches = set(), []
        for tok in {t for t in key.split() if len(t) > 1}:
            for r in conn.execute("SELECT * FROM authors WHERE name_key LIKE ? OR name_key LIKE ?",
                                  (f"% {tok}", f"{tok} %")):
                if r["id"] not in seen and name_forms_compatible(name, r["name"]):
                    seen.add(r["id"])
                    matches.append(_record(conn, r))
        return FindAuthorsResult(matched_on="name_variant" if matches else None,
                                 matches=sorted(matches, key=lambda m: m.author_id))
    finally:
        conn.close()


def _record(conn: sqlite3.Connection, r: sqlite3.Row) -> AuthorRecord:
    twins = [x["id"] for x in conn.execute("SELECT id FROM authors WHERE name_key = ? AND id != ?",
                                           (r["name_key"], r["id"]))]
    works = conn.execute("SELECT COUNT(*) FROM authorships WHERE author_id = ?", (r["id"],)).fetchone()[0]
    return AuthorRecord(author_id=r["id"], name=r["name"], orcid=r["orcid"], email=r["email"], same_name_ids=twins,
                        works_count=works)


@mcp.tool()
def get_author(author_id: str) -> AuthorRecord:
    """Profile of one author, including other records that share the same name."""
    inject("get_author")
    conn = _db()
    try:
        return _record(conn, _require_author(conn, author_id))
    finally:
        conn.close()


@mcp.tool()
def get_coauthors(author_id: str, since_year: int) -> CoauthorsResult:
    """Every co-authorship of this author from since_year onwards, with the paper as evidence."""
    inject("get_coauthors")
    conn = _db()
    try:
        _require_author(conn, author_id)
        rows = conn.execute("""
            SELECT o.author_id AS cid, a.name AS cname, w.id AS wid, w.title, w.year, w.doi
            FROM authorships me
            JOIN authorships o ON o.work_id = me.work_id AND o.author_id != me.author_id
            JOIN works w ON w.id = me.work_id
            JOIN authors a ON a.id = o.author_id
            WHERE me.author_id = ? AND w.year >= ?
            ORDER BY w.year DESC, w.id
        """, (author_id, since_year)).fetchall()
        cluster = _clusters(conn, {r["cid"] for r in rows})
        return CoauthorsResult(author_id=author_id, since_year=since_year, links=[
            CoauthorLink(coauthor_id=r["cid"], coauthor_name=r["cname"], work_id=r["wid"], title=r["title"],
                         year=r["year"], doi=r["doi"], coauthor_cluster=cluster.get(r["cid"])) for r in rows])
    finally:
        conn.close()


def _linked_data(conn: sqlite3.Connection) -> bool:
    """False for a database created before record linkage existed (no link tables)."""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'record_links'").fetchone()         is not None


def _clusters(conn: sqlite3.Connection, ids: set[str]) -> dict[str, str]:
    """Cluster id of each record that is linked to others as the same person (none before linking ran)."""
    if not ids or not _linked_data(conn):
        return {}
    out: dict[str, str] = {}
    ids_l = sorted(ids)
    for i in range(0, len(ids_l), 500):
        chunk = ids_l[i:i + 500]
        out.update(conn.execute(f"SELECT author_id, cluster_id FROM author_clusters WHERE author_id IN "
                                f"({','.join('?' * len(chunk))})", chunk).fetchall())
    return out


@mcp.tool()
def get_linked_records(author_id: str) -> LinkedRecordsResult:
    """Other records that are probably the same person (from the record-linkage job), with the evidence:
    co-authors and institutions the two records share. strength is 'same_person' or 'possible'."""
    inject("get_linked_records")
    conn = _db()
    try:
        _require_author(conn, author_id)
        if not _linked_data(conn):
            return LinkedRecordsResult(author_id=author_id)
        cluster = _clusters(conn, {author_id}).get(author_id)
        rows = conn.execute("""
            SELECT l.linked_id, a.name, l.strength, l.evidence FROM record_links l
            JOIN authors a ON a.id = l.linked_id WHERE l.author_id = ? ORDER BY l.linked_id
        """, (author_id,)).fetchall()
        links = []
        for r in rows:
            ev = json.loads(r["evidence"])
            co = ev.get("shared_coauthors", [])
            names = {x["id"]: x["name"] for x in conn.execute(
                f"SELECT id, name FROM authors WHERE id IN ({','.join('?' * len(co))})", co)} if co else {}
            inst = ev.get("shared_institutions", [])
            inames = {x["id"]: x["name"] for x in conn.execute(
                f"SELECT id, name FROM institutions WHERE id IN ({','.join('?' * len(inst))})", inst)} if inst else {}
            parts = [f"{len(co)} shared co-author(s)"] if co else []
            if inst:
                parts.append("shared institution " + ", ".join(inames.get(i, i) for i in inst))
            if ev.get("same_field"):
                parts.append("same field")
            links.append(LinkedRecord(author_id=r["linked_id"], name=r["name"], strength=r["strength"],
                                      shared_coauthors=[names.get(x, x) for x in co],
                                      shared_institutions=[inames.get(i, i) for i in inst],
                                      same_field=bool(ev.get("same_field")),
                                      reason="; ".join(parts) or "compatible name"))
        return LinkedRecordsResult(author_id=author_id, cluster_id=cluster, links=links)
    finally:
        conn.close()


@mcp.tool()
def get_affiliations(author_id: str) -> AffiliationsResult:
    """Current and past institutions (end_year null means current)."""
    inject("get_affiliations")
    conn = _db()
    try:
        _require_author(conn, author_id)
        rows = conn.execute("""
            SELECT i.id, i.ror_id, i.name, i.email_domain, f.start_year, f.end_year
            FROM author_affiliations f JOIN institutions i ON i.id = f.institution_id
            WHERE f.author_id = ? ORDER BY f.start_year
        """, (author_id,)).fetchall()
        return AffiliationsResult(author_id=author_id, affiliations=[
            Affiliation(institution_id=r["id"], ror_id=r["ror_id"], name=r["name"], email_domain=r["email_domain"],
                        start_year=r["start_year"], end_year=r["end_year"]) for r in rows])
    finally:
        conn.close()


if __name__ == "__main__":
    mcp.run()
