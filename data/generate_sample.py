"""Build the app's dataset: the realistic synthetic world, ready to use.

    python -m data.generate_sample                   # seed 42, 5,000 people -> the app's database (RG_DB_PATH)
    python -m data.generate_sample --seed 7 --authors 2000

Four steps (the first three deterministic):
1. data/realistic.py: a latent "true" world (people, institutions, papers, manuscripts) and the noisy database the
   app sees, with ground truth from an independent oracle (data/ground_truth.json);
2. record linkage (data/link_records.py): links author records that are probably the same person;
3. scripted reviewer replies (data/realistic_replies.py) for the invitations page's mock inbox;
4. demo accounts (data/seed_users.py): 2 editors and 3 reviewers, listed in data/demo_users.json.

To use real data instead, run data/ingest_openalex.py (needs network and a key). The tests use their own small
fixture with hand-planted cases (tests/fixtures/planted_data.py).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from data import realistic, realistic_replies  # noqa: E402
from data.link_records import run as link_records  # noqa: E402


def generate(db_path: Path, gt_path: Path = realistic.GT_PATH, seed: int = 42, authors: int = 5000,
             users: bool = False) -> dict:
    t = time.perf_counter()
    gt = realistic.build(db_path, gt_path, seed=seed, authors=authors)
    links = link_records(db_path)
    replies = realistic_replies.write(db_path, gt)
    out = {**gt["stats"], "noise": gt["noise_counts"], "record_links": links, "scripted_replies": replies,
           "db": str(db_path), "ground_truth": str(gt_path)}
    if users:
        from data.seed_users import seed as seed_users
        res = seed_users(db_path, ROOT / "data" / "demo_users.json")
        out["demo_users"] = {"file": "data/demo_users.json", "demo_manuscript": res["demo_manuscript"],
                             "accounts": [f"{a['username']} / {a['password']} ({a['role']})" for a in res["accounts"]]}
    out["seconds"] = round(time.perf_counter() - t, 1)
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Build the app's dataset (realistic synthetic data).")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--authors", type=int, default=5000, help="number of true people")
    ap.add_argument("--db", help="database path (default: RG_DB_PATH, i.e. data/reviewguard.db)")
    ap.add_argument("--no-users", action="store_true", help="skip the demo accounts")
    args = ap.parse_args(argv)
    db = Path(args.db) if args.db else Path(get_settings().db_path)
    print(json.dumps(generate(db, seed=args.seed, authors=args.authors, users=not args.no_users), indent=2))


if __name__ == "__main__":
    main()
