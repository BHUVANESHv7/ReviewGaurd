"""Build the author database from real OpenAlex data (optional).

NOTE: written against the public OpenAlex REST API but NOT run in the build
environment (no network there). Test it on your machine before relying on it.

OpenAlex is free and CC0. Get a free API key at https://openalex.org/settings/api
and set OPENALEX_API_KEY. Example:

    python -m data.ingest_openalex --search "graph neural networks" --search "federated learning" \
        --per-query 400 --since 2016

It writes institutions, authors, affiliations, works and authorships into the
same schema the sample generator uses. Reviewer load is unknown for real people,
so every author gets 0 active reviews (editorial-mcp reports known=False).
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.db import closing_conn, init_db  # noqa: E402
from data.generate_sample import name_key  # noqa: E402

API = "https://api.openalex.org"


def _get(path: str, params: dict, key: str, retries: int = 4) -> dict:
    params = {**params, "api_key": key} if key else params
    for attempt in range(retries):
        r = requests.get(f"{API}{path}", params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError(f"OpenAlex failed after {retries} attempts: {path}")


def _abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = sorted((i, w) for w, idxs in inv.items() for i in idxs)
    return " ".join(w for _, w in pos)


def ingest(queries: list[str], per_query: int, since: int, key: str, db_path: Path) -> None:
    init_db(db_path)
    seen_works: set[str] = set()
    with closing_conn(db_path) as c:
        for q in queries:
            cursor, fetched = "*", 0
            while cursor and fetched < per_query:
                data = _get("/works", {"search": q, "filter": f"from_publication_date:{since}-01-01",
                                       "per-page": 100, "cursor": cursor}, key)
                for wk in data.get("results", []):
                    wid = wk["id"].rsplit("/", 1)[-1]
                    if wid in seen_works:
                        continue
                    seen_works.add(wid)
                    c.execute("INSERT OR IGNORE INTO works VALUES (?,?,?,?,?,?)",
                              (wid, wk.get("title") or "", _abstract(wk.get("abstract_inverted_index")),
                               wk.get("publication_year") or since, wk.get("doi"), q))
                    for pos, au in enumerate(wk.get("authorships", [])):
                        a = au.get("author") or {}
                        if not a.get("id"):
                            continue
                        aid = a["id"].rsplit("/", 1)[-1]
                        name = a.get("display_name") or aid
                        orcid = (a.get("orcid") or "").replace("https://orcid.org/", "") or None
                        c.execute("INSERT OR IGNORE INTO authors VALUES (?,?,?,?,?,?)",
                                  (aid, name, name_key(name), orcid, None, q))
                        c.execute("INSERT OR IGNORE INTO authorships VALUES (?,?,?)", (wid, aid, pos))
                        c.execute("INSERT OR IGNORE INTO reviewer_load VALUES (?,0,0)", (aid,))
                        for inst in au.get("institutions", []):
                            if not inst.get("id"):
                                continue
                            iid = inst["id"].rsplit("/", 1)[-1]
                            c.execute("INSERT OR IGNORE INTO institutions VALUES (?,?,?,?,?)",
                                      (iid, inst.get("ror"), inst.get("display_name") or iid,
                                       inst.get("country_code"), None))
                            yr = wk.get("publication_year") or since
                            # One row per (author, institution, year seen); collapse to a span below.
                            c.execute("INSERT INTO author_affiliations VALUES (?,?,?,?)", (aid, iid, yr, yr))
                    fetched += 1
                cursor = data.get("meta", {}).get("next_cursor")
            print(f"{q!r}: {fetched} works")
        # Collapse per-year affiliation rows into spans; the latest span stays open (current).
        c.executescript("""
            CREATE TEMP TABLE spans AS
              SELECT author_id, institution_id, MIN(start_year) s, MAX(end_year) e
              FROM author_affiliations GROUP BY author_id, institution_id;
            DELETE FROM author_affiliations;
            INSERT INTO author_affiliations
              SELECT sp.author_id, sp.institution_id, sp.s,
                     CASE WHEN sp.e = (SELECT MAX(e) FROM spans x WHERE x.author_id = sp.author_id)
                          THEN NULL ELSE sp.e END
              FROM spans sp;
        """)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--search", action="append", required=True)
    ap.add_argument("--per-query", type=int, default=300)
    ap.add_argument("--since", type=int, default=2016)
    args = ap.parse_args()
    ingest(args.search, args.per_query, args.since, os.environ.get("OPENALEX_API_KEY", ""),
           get_settings().db_path)
