"""Record linkage: find author records that are probably the same person.

Bibliographic databases often hold one person under two records (a profile split when an affiliation or the
form of the name changed). Each record then shows only part of that person's papers, so a conflict on the other
record is invisible. This module links such records, deterministically and without an LLM, the way a search
index is built: `python -m data.link_records` writes the `record_links` and `author_clusters` tables.

Only records whose names are compatible forms of each other are compared ("M. Okafor" ~ "Maya Okafor" ~
"Okafor Maya"). For each such pair:

* never linked: two different ORCIDs, or both records on the same paper (one person is not listed twice);
* evidence: co-authors they share (only through papers with at most LARGE_PAPER authors: a 200-author paper
  says little about identity), institutions they share, the same research field;
* 'same_person': at least 3 shared co-authors, or 2 plus a shared institution;
* 'possible': at least 1 shared co-author, or a shared institution in the same field.

Known limit: pairwise comparison within name blocks is fine for thousands of records; millions need a proper
blocking index.
"""
from __future__ import annotations

import itertools
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field

from app.text import name_forms_compatible, name_key

LARGE_PAPER = 25
SAME_MIN_SHARED = 3
SAME_MIN_SHARED_WITH_INSTITUTION = 2


@dataclass
class Link:
    a: str
    b: str
    strength: str  # same_person | possible
    shared_coauthors: list[str] = field(default_factory=list)  # record ids
    shared_institutions: list[str] = field(default_factory=list)  # institution ids
    same_field: bool = False


def _family_first(name: str) -> str:
    parts = name_key(name).split()
    return " ".join(parts[1:] + parts[:1]) if len(parts) > 1 else name_key(name)


def compatible(a: str, b: str) -> bool:
    """name_forms_compatible, also when one record writes the family name first ("Okafor M." ~ "Maya Okafor")."""
    return (name_forms_compatible(a, b) or name_forms_compatible(_family_first(a), b)
            or name_forms_compatible(a, _family_first(b)))


def classify(n_shared: int, shared_institution: bool, same_field: bool) -> str | None:
    if n_shared >= SAME_MIN_SHARED or (n_shared >= SAME_MIN_SHARED_WITH_INSTITUTION and shared_institution):
        return "same_person"
    if n_shared >= 1 or (shared_institution and same_field):
        return "possible"
    return None


def find_links(conn: sqlite3.Connection) -> list[Link]:
    authors = {r[0]: tuple(r[1:]) for r in conn.execute("SELECT id, name, orcid, primary_topic FROM authors")}
    size = dict(conn.execute("SELECT work_id, COUNT(*) FROM authorships GROUP BY work_id"))
    together: dict[str, set[str]] = defaultdict(set)  # on any paper together
    coauthors: dict[str, set[str]] = defaultdict(set)  # through papers of at most LARGE_PAPER authors
    for wid, a, b in conn.execute("SELECT x.work_id, x.author_id, y.author_id FROM authorships x "
                                  "JOIN authorships y ON x.work_id = y.work_id AND x.author_id != y.author_id"):
        together[a].add(b)
        if size[wid] <= LARGE_PAPER:
            coauthors[a].add(b)
    insts: dict[str, set[str]] = defaultdict(set)
    for aid, iid in conn.execute("SELECT author_id, institution_id FROM author_affiliations"):
        insts[aid].add(iid)
    blocks: dict[str, list[str]] = defaultdict(list)
    for rid, (name, _, _) in authors.items():
        for tok in set(name_key(name).split()):
            if len(tok) > 1:
                blocks[tok].append(rid)
    seen: set[tuple[str, str]] = set()
    links: list[Link] = []
    for tok in sorted(blocks):
        for x, y in itertools.combinations(sorted(blocks[tok]), 2):
            if (x, y) in seen:
                continue
            seen.add((x, y))
            (nx, ox, fx), (ny, oy, fy) = authors[x], authors[y]
            if (ox and oy and ox != oy) or y in together[x] or not compatible(nx, ny):
                continue
            shared = sorted((coauthors[x] & coauthors[y]) - {x, y})
            shared_inst = sorted(insts[x] & insts[y])
            same_field = bool(fx and fx == fy)
            strength = classify(len(shared), bool(shared_inst), same_field)
            if strength:
                links.append(Link(x, y, strength, shared, shared_inst, same_field))
    return links


def clusters(links: list[Link]) -> dict[str, str]:
    """Union-find over 'same_person' links. Returns record id -> cluster id (smallest record id)."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for l in links:
        if l.strength == "same_person":
            ra, rb = find(l.a), find(l.b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    return {x: find(x) for x in parent}


def write_links(conn: sqlite3.Connection, links: list[Link]) -> dict[str, int]:
    conn.execute("DELETE FROM record_links")
    conn.execute("DELETE FROM author_clusters")
    rows = []
    for l in links:
        ev = json.dumps({"shared_coauthors": l.shared_coauthors, "shared_institutions": l.shared_institutions,
                         "same_field": l.same_field}, sort_keys=True)
        rows += [(l.a, l.b, l.strength, ev), (l.b, l.a, l.strength, ev)]
    conn.executemany("INSERT INTO record_links VALUES (?,?,?,?)", rows)
    cl = clusters(links)
    conn.executemany("INSERT INTO author_clusters VALUES (?,?)", sorted(cl.items()))
    conn.commit()
    return {"same_person": sum(l.strength == "same_person" for l in links),
            "possible": sum(l.strength == "possible" for l in links),
            "clustered_records": len(cl)}


def link_database(conn: sqlite3.Connection) -> dict[str, int]:
    return write_links(conn, find_links(conn))
