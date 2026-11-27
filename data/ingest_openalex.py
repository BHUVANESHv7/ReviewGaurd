"""Build a separate database from real OpenAlex data.

    python -m data.ingest_openalex --search "graph neural networks" --search "federated learning" \
        --per-query 400 --since 2016 --manuscripts 8

OpenAlex is free and CC0. Get a free API key at https://openalex.org/settings/api and put it in .env as
OPENALEX_API_KEY=... (it is read from the environment, never printed or stored).

It writes to its OWN file, data/openalex.db by default, never to the synthetic data/reviewguard.db: a database that
already holds other data is refused. Run the app on it with run-openalex.ps1 (RG_DB_PATH=data/openalex.db).

Steps:
1. Works matching each --search (title, abstract, year, DOI, authors with ORCID, institutions) go into the same
   schema the synthetic generator uses. Affiliations come from the institutions listed on each paper, collapsed
   into one span per author and institution; the latest is treated as current.
2. Manuscripts: --manuscripts N recent papers become test manuscripts (MS-OA001...). Each is held out: removed from
   the paper tables and never re-imported, so it looks unpublished. Only papers whose every author has at least
   two other papers in the database are used, so the authors can be identified and checked.
3. Record linkage (data/link_records.py) and demo accounts (data/seed_users.py, written to
   data/demo_users-openalex.json). Skip them with --no-link / --no-users.

Known gaps of real data: reviewer load is unknown (everyone gets 0 active reviews), institutions have no email
domain, there is no ground truth, and the mock inbox has no scripted replies.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Callable, Iterable

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402,F401 - loads .env (OPENALEX_API_KEY)
from app.db import closing_conn, init_db  # noqa: E402
from app.text import name_key  # noqa: E402

API = "https://api.openalex.org"
DEFAULT_DB = ROOT / "data" / "openalex.db"
DEFAULT_USERS = ROOT / "data" / "demo_users-openalex.json"
SOURCE = "openalex"
SELECT = "id,title,abstract_inverted_index,publication_year,doi,authorships,keywords"

Fetch = Callable[[str, dict], dict]


class NotAnOpenAlexDatabase(RuntimeError):
    pass


# ------------------------------------------------------------------ HTTP ---
def make_fetch(key: str, retries: int = 4) -> Fetch:
    def fetch(path: str, params: dict) -> dict:
        p = {**params, "api_key": key} if key else params
        for attempt in range(retries):
            r = requests.get(f"{API}{path}", params=p, timeout=30)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (401, 403):
                raise RuntimeError(f"OpenAlex refused the request (HTTP {r.status_code}): check OPENALEX_API_KEY")
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"OpenAlex failed after {retries} attempts: {path}")
    return fetch


def _abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = sorted((i, w) for w, idxs in inv.items() for i in idxs)
    return " ".join(w for _, w in pos)


def _short(oa_id: str | None) -> str | None:
    return oa_id.rsplit("/", 1)[-1] if oa_id else None


def parse_work(wk: dict, query: str, since: int) -> dict | None:
    """One OpenAlex work as plain rows; None when it has no usable id or title."""
    wid = _short(wk.get("id"))
    title = (wk.get("title") or "").strip()
    if not wid or not title:
        return None
    year = wk.get("publication_year") or since
    authors = []
    for pos, au in enumerate(wk.get("authorships") or []):
        a = au.get("author") or {}
        aid = _short(a.get("id"))
        if not aid:
            continue
        name = a.get("display_name") or aid
        orcid = (a.get("orcid") or "").replace("https://orcid.org/", "") or None
        insts = [{"id": _short(i["id"]), "ror": i.get("ror"), "name": i.get("display_name") or _short(i["id"]),
                  "country": i.get("country_code")}
                 for i in (au.get("institutions") or []) if i.get("id")]
        authors.append({"id": aid, "name": name, "orcid": orcid, "position": pos, "institutions": insts})
    keywords = [k.get("display_name") for k in (wk.get("keywords") or []) if k.get("display_name")][:6]
    return {"id": wid, "title": title, "abstract": _abstract(wk.get("abstract_inverted_index")), "year": year,
            "doi": wk.get("doi"), "query": query, "authors": authors, "keywords": keywords}


# -------------------------------------------------------------- database ---
def _info(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM dataset_info WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def _set_info(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT INTO dataset_info(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))


def open_target(db_path: Path) -> None:
    """Create the database, or check that an existing one was built by this importer."""
    if db_path.exists():  # inspect read-only first: a refused database is left exactly as it was
        c = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            source = None
            if "dataset_info" in tables:
                row = c.execute("SELECT value FROM dataset_info WHERE key = 'source'").fetchone()
                source = json.loads(row[0]) if row else None
            has_data = any(t in tables and c.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                           for t in ("authors", "manuscripts"))
        finally:
            c.close()
        if source is None and has_data:
            raise NotAnOpenAlexDatabase(
                f"{db_path} already holds other data (for example the synthetic dataset). OpenAlex data goes into "
                f"its own file: use --db data/openalex.db or another new path.")
        if source not in (None, SOURCE):
            raise NotAnOpenAlexDatabase(f"{db_path} was built from {source!r}, not OpenAlex")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    init_db(db_path)
    with closing_conn(db_path) as c:
        c.execute("CREATE TABLE IF NOT EXISTS dataset_info (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        _set_info(c, "source", SOURCE)


def store_work(c: sqlite3.Connection, w: dict) -> set[str]:
    """Insert one parsed work; returns the author ids it touched."""
    c.execute("INSERT OR IGNORE INTO works VALUES (?,?,?,?,?,?)",
              (w["id"], w["title"], w["abstract"], w["year"], w["doi"], w["query"]))
    touched = set()
    for a in w["authors"]:
        c.execute("INSERT OR IGNORE INTO authors VALUES (?,?,?,?,?,?)",
                  (a["id"], a["name"], name_key(a["name"]), a["orcid"], None, w["query"]))
        if a["orcid"]:  # an author first seen without ORCID gets it from a later paper
            c.execute("UPDATE authors SET orcid = ? WHERE id = ? AND orcid IS NULL", (a["orcid"], a["id"]))
        c.execute("INSERT OR IGNORE INTO authorships VALUES (?,?,?)", (w["id"], a["id"], a["position"]))
        c.execute("INSERT OR IGNORE INTO reviewer_load VALUES (?,0,0)", (a["id"],))
        for inst in a["institutions"]:
            if inst["ror"] and c.execute("SELECT 1 FROM institutions WHERE ror_id = ? AND id != ?",
                                         (inst["ror"], inst["id"])).fetchone():
                inst = {**inst, "ror": None}  # ror_id is UNIQUE; keep the first institution that claimed it
            c.execute("INSERT OR IGNORE INTO institutions VALUES (?,?,?,?,?)",
                      (inst["id"], inst["ror"], inst["name"], inst["country"], None))
            # one row per (author, institution, year seen); collapse_affiliations turns them into spans
            c.execute("INSERT INTO author_affiliations VALUES (?,?,?,?)", (a["id"], inst["id"], w["year"], w["year"]))
        touched.add(a["id"])
    return touched


def collapse_affiliations(c: sqlite3.Connection, author_ids: Iterable[str]) -> None:
    """Per-year rows -> one span per (author, institution); the author's latest span stays open (current).

    Only the given authors are touched, so nothing else in the database is rewritten.
    """
    ids = sorted(set(author_ids))
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        rows = c.execute(f"SELECT author_id, institution_id, MIN(start_year), MAX(COALESCE(end_year, start_year)) "
                         f"FROM author_affiliations WHERE author_id IN ({q}) GROUP BY author_id, institution_id",
                         chunk).fetchall()
        latest: dict[str, int] = {}
        for aid, _, _, e in rows:
            latest[aid] = max(latest.get(aid, e), e)
        c.execute(f"DELETE FROM author_affiliations WHERE author_id IN ({q})", chunk)
        c.executemany("INSERT INTO author_affiliations VALUES (?,?,?,?)",
                      [(aid, iid, s, None if e == latest[aid] else e) for aid, iid, s, e in rows])


def ingest(queries: list[str], per_query: int, since: int, fetch: Fetch, db_path: Path,
           log: Callable[[str], None] = print) -> list[dict]:
    """Fetch and store works. Returns the parsed works (manuscript candidates)."""
    open_target(db_path)
    parsed: list[dict] = []
    touched: set[str] = set()
    with closing_conn(db_path) as c:
        held_out = set(_info(c, "held_out_works", []))
        seen: set[str] = set()
        for q in queries:
            cursor, fetched = "*", 0
            while cursor and fetched < per_query:
                data = fetch("/works", {"search": q, "filter": f"from_publication_date:{since}-01-01",
                                        "per-page": min(100, per_query), "cursor": cursor, "select": SELECT})
                results = data.get("results") or []
                for wk in results:
                    w = parse_work(wk, q, since)
                    fetched += 1
                    if not w or w["id"] in seen or w["id"] in held_out:
                        continue
                    seen.add(w["id"])
                    touched |= store_work(c, w)
                    parsed.append(w)
                cursor = (data.get("meta") or {}).get("next_cursor") if results else None
            log(f"{q!r}: {fetched} works fetched")
        collapse_affiliations(c, touched)
        _set_info(c, "queries", sorted(set(_info(c, "queries", [])) | set(queries)))
        _set_info(c, "since", since)
    return parsed


def _round_robin(works: list[dict]) -> list[dict]:
    """Newest first within each search query, taking one paper from each query in turn."""
    by_query: dict[str, list[dict]] = {}
    for w in sorted(works, key=lambda w: (-w["year"], w["id"])):
        by_query.setdefault(w["query"], []).append(w)
    out = []
    while any(by_query.values()):
        for q in list(by_query):
            if by_query[q]:
                out.append(by_query[q].pop(0))
    return out


def expand_authors(c: sqlite3.Connection, author_ids: Iterable[str], since: int, fetch: Fetch, label: str,
                   batch: int = 25, max_pages: int = 10) -> int:
    """Fetch every work since `since` by these authors, so their co-authors and institutions are known.

    A topic search alone gives each author one or two papers: too little history to find a conflict. Returns the
    number of works stored. Held-out manuscript papers are never stored.
    """
    held_out = set(_info(c, "held_out_works", []))
    ids = sorted(set(author_ids))
    touched: set[str] = set()
    stored = 0
    for i in range(0, len(ids), batch):
        chunk = ids[i:i + batch]
        cursor, pages = "*", 0
        while cursor and pages < max_pages:
            data = fetch("/works", {"filter": f"author.id:{'|'.join(chunk)},from_publication_date:{since}-01-01",
                                    "per-page": 100, "cursor": cursor, "select": SELECT})
            results = data.get("results") or []
            for wk in results:
                w = parse_work(wk, label, since)
                if not w or w["id"] in held_out:
                    continue
                if not c.execute("SELECT 1 FROM works WHERE id = ?", (w["id"],)).fetchone():
                    stored += 1
                touched |= store_work(c, w)
            pages += 1
            cursor = (data.get("meta") or {}).get("next_cursor") if results else None
    collapse_affiliations(c, touched)
    return stored


def make_manuscripts(db_path: Path, works: list[dict], n: int, min_other_papers: int = 2,
                     max_authors: int = 8, min_abstract: int = 300, fetch: Fetch | None = None,
                     since: int = 2016, log: Callable[[str], None] = print) -> list[str]:
    """Turn up to n recent papers into held-out test manuscripts. Returns the new manuscript ids.

    With `fetch`, the authors of the most promising papers first get their full publication history
    (expand_authors), which both qualifies them (min_other_papers) and gives the conflict rules something to find.
    """
    if n <= 0 or not works:
        return []
    if fetch is not None:
        with closing_conn(db_path) as c:
            held = set(_info(c, "held_out_works", []))
            top = max(w["year"] for w in works)
            pool = [w for w in works if w["year"] >= top - 2 and len(w["abstract"]) >= min_abstract
                    and 2 <= len(w["authors"]) <= max_authors and w["id"] not in held]
            picked, used = [], set()
            for w in _round_robin(pool):  # up to 2n papers with distinct authors, alternating between queries
                ids = {a["id"] for a in w["authors"]}
                if not ids & used:
                    picked.append(w)
                    used |= ids
                if len(picked) >= 2 * n:
                    break
            for q_ in sorted({p["query"] for p in picked}):
                authors = {a["id"] for p in picked if p["query"] == q_ for a in p["authors"]}
                added = expand_authors(c, authors, since, fetch, q_)
                log(f"{q_!r}: {added} more works by {len(authors)} candidate manuscript authors")
    with closing_conn(db_path) as c:
        held_out = list(_info(c, "held_out_works", []))
        top_year = max(w["year"] for w in works)
        pool = [w for w in works
                if w["year"] >= top_year - 2 and len(w["abstract"]) >= min_abstract
                and 2 <= len(w["authors"]) <= max_authors and w["id"] not in held_out]
        order = _round_robin(pool)  # alternate between the search queries, so the manuscripts cover every topic
        n_existing = c.execute("SELECT COUNT(*) FROM manuscripts WHERE id LIKE 'MS-OA%'").fetchone()[0]
        made: list[str] = []
        used_authors: set[str] = set()
        for w in order:
            if len(made) >= n:
                break
            ids = [a["id"] for a in w["authors"]]
            if used_authors & set(ids):
                continue  # one manuscript per author keeps the test set varied
            others = [c.execute("SELECT COUNT(*) FROM authorships WHERE author_id = ? AND work_id != ?",
                                (aid, w["id"])).fetchone()[0] for aid in ids]
            if min(others) < min_other_papers:
                continue
            mid = f"MS-OA{n_existing + len(made) + 1:03d}"
            c.execute("DELETE FROM authorships WHERE work_id = ?", (w["id"],))
            c.execute("DELETE FROM works WHERE id = ?", (w["id"],))
            c.execute("INSERT INTO manuscripts(id, title, abstract, keywords, submitted_year, suggested_reviewers, "
                      "status, created_at) VALUES (?,?,?,?,?,?,?,?)",
                      (mid, w["title"], w["abstract"], json.dumps(w["keywords"] or [w["query"]]), w["year"], "[]",
                       "submitted", time.time()))
            c.executemany("INSERT INTO manuscript_authors VALUES (?,?,?,?,?)",
                          [(mid, i, a["name"], None, a["orcid"]) for i, a in enumerate(w["authors"])])
            held_out.append(w["id"])
            used_authors |= set(ids)
            made.append(mid)
        _set_info(c, "held_out_works", held_out)
    return made


def build(queries: list[str], per_query: int, since: int, n_manuscripts: int, db_path: Path, fetch: Fetch,
          link: bool = True, users: bool = True, users_out: Path = DEFAULT_USERS,
          log: Callable[[str], None] = print) -> dict:
    t = time.perf_counter()
    works = ingest(queries, per_query, since, fetch, db_path, log)
    made = make_manuscripts(db_path, works, n_manuscripts, fetch=fetch, since=since, log=log)
    log(f"manuscripts: {', '.join(made) or 'none (no paper met the conditions)'}")
    out: dict = {"db": str(db_path), "works_fetched": len(works), "manuscripts": made}
    if link:
        from data.link_records import run as link_records
        out["record_links"] = link_records(db_path)
    if users:
        from data.seed_users import seed
        res = seed(db_path, users_out, require_reviewers=False)
        out["demo_users"] = {"file": str(users_out), "demo_manuscript": res["demo_manuscript"],
                             "accounts": [f"{a['username']} ({a['role']})" for a in res["accounts"]]}
    with closing_conn(db_path) as c:
        out["totals"] = {t_: c.execute(f"SELECT COUNT(*) FROM {t_}").fetchone()[0]
                         for t_ in ("authors", "works", "institutions", "manuscripts")}
    out["seconds"] = round(time.perf_counter() - t, 1)
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Build a separate ReviewGuard database from OpenAlex.")
    ap.add_argument("--search", action="append", required=True, help="a search query; repeat for several topics")
    ap.add_argument("--per-query", type=int, default=300, help="works to fetch per query")
    ap.add_argument("--since", type=int, default=2016, help="earliest publication year")
    ap.add_argument("--manuscripts", type=int, default=8, help="recent papers to hold out as test manuscripts")
    ap.add_argument("--db", default=str(DEFAULT_DB), help="output database (default: data/openalex.db)")
    ap.add_argument("--no-link", action="store_true", help="skip record linkage")
    ap.add_argument("--no-users", action="store_true", help="skip the demo accounts")
    args = ap.parse_args(argv)
    key = os.environ.get("OPENALEX_API_KEY", "")
    if not key:
        print("note: OPENALEX_API_KEY is not set; OpenAlex may limit or refuse requests without it")
    try:
        res = build(args.search, args.per_query, args.since, args.manuscripts, Path(args.db), make_fetch(key),
                    link=not args.no_link, users=not args.no_users)
    except NotAnOpenAlexDatabase as e:
        sys.exit(f"error: {e}")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
