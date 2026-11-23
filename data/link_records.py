"""Link author records that are probably the same person (see app/linkage.py).

    python -m data.link_records                      # the database in RG_DB_PATH / .env
    python -m data.link_records --db path/to/other.db

Rebuilds the record_links and author_clusters tables. `python -m data.generate_sample` runs it for you; run it
again after loading or changing author data (e.g. data/ingest_openalex.py), the way you rebuild a search index.
Without it the tables are empty and the conflict check behaves as before.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.db import closing_conn, init_db  # noqa: E402
from app.linkage import link_database  # noqa: E402


def run(db_path: Path | str) -> dict[str, int]:
    init_db(db_path)  # creates the link tables in an older database
    with closing_conn(db_path) as conn:
        return link_database(conn)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", help="database path (default: RG_DB_PATH)")
    args = ap.parse_args(argv)
    if args.db:
        path = Path(args.db)
    else:
        from app.config import get_settings
        path = Path(get_settings().db_path)
    t = time.perf_counter()
    counts = run(path)
    print(f"{path}: {counts['same_person']} same-person links, {counts['possible']} possible links, "
          f"{counts['clustered_records']} records in clusters ({time.perf_counter() - t:.1f} s)")


if __name__ == "__main__":
    main()
