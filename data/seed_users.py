"""Seed demo accounts: 2 editors (one senior) and 3 reviewers linked to real author records of the dataset.

    python -m data.seed_users [--db data/reviewguard.db]     (data.generate_sample runs it for you)

The reviewers are chosen so the declaration demo works out of the box: an offline probe run (on a scratch copy,
no LLM) finds a manuscript where three CLEAR, non-overloaded candidates exist, one of whom shared an institution
with a manuscript author in the past, outside the conflict window. That reviewer is CLEAR, but answering "No" to
"Have you shared an institution with an author (currently or in the past)?" produces a DISCREPANCY marked "outside
the policy window": a factual mismatch for the editor to look at, not a conflict.

Demo passwords are for local demos only (written to data/demo_users.json, git-ignored). Use
`python -m data.seed_users --add USER --role editor` style commands, or app.auth.create_user, for real accounts.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEMO_EDITORS = [
    {"username": "editor@demo", "password": "demo-editor-1", "name": "Morgan Lee", "is_senior": False},
    {"username": "chief@demo", "password": "demo-chief-1", "name": "Sam Rivera", "is_senior": True},
]
REVIEWER_PASSWORDS = ["demo-reviewer-1", "demo-reviewer-2", "demo-reviewer-3"]
MAX_PROBES = 12


def _overlap(a: dict, b: dict, now: int) -> tuple[int, int] | None:
    start = max(a["start_year"], b["start_year"])
    end = min(a["end_year"] or now, b["end_year"] or now)
    return (start, end) if start <= end else None


def choose(db_path: Path, fallback: bool = False) -> dict:
    """Probe runs (offline) until a manuscript has the three reviewers the demo needs.

    fallback=True (real data): if no manuscript has the past-shared-institution reviewer, use the first one with
    three CLEAR reviewers instead (discrepancy None), so the reviewer portal can still be shown."""
    tmp = Path(tempfile.mkdtemp(prefix="rg-seed-"))
    probe = tmp / "probe.db"
    shutil.copy(db_path, probe)
    old = {k: os.environ.get(k) for k in ("RG_DB_PATH", "RG_OUTBOX_DIR", "RG_INDEX_CACHE", "RG_TOOL_TIMEOUT")}
    os.environ.update(RG_DB_PATH=str(probe), RG_OUTBOX_DIR=str(tmp / "outbox"), RG_INDEX_CACHE="1",
                      RG_TOOL_TIMEOUT="30")
    try:
        from app.config import Settings
        from app.db import Store
        from app.jobs import JobManager
        store = Store(probe)
        jm = JobManager(store, Settings(), providers=[])  # no LLM: the probe must not send anything anywhere
        mids = [r["id"] for r in store.query("SELECT id FROM manuscripts ORDER BY id")][:MAX_PROBES]
        plain = None  # fallback: first manuscript with three CLEAR reviewers
        for mid in mids:
            rid = jm.create_run(mid, {"topics": {"require_confirmation": False}})
            asyncio.run(jm.execute(rid))
            state = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"] or "{}")
            if not state.get("reports"):
                continue
            year = state["ms_context"]["submitted_year"]
            authors = state["ms_context"]["authors"]
            short = [s["author_id"] for s in state.get("shortlist", [])]
            clear = [c for c, r in state["reports"].items() if r["verdict"] == "CLEAR" and not r["overloaded"]
                     and not c.startswith("unresolved:")]
            order = short + [c for c in clear if c not in short]
            if plain is None and len(order) >= 3:
                plain = {"manuscript_id": mid, "discrepancy": None, "reviewers": order[:3],
                         "names": {c: state["reports"][c]["candidate_name"] for c in order[:3]}}
            ravi = None
            for cid in order:
                affs = state["reports"][cid]["profile"]["affiliations"]
                for au in authors:
                    for aa in au["affiliations"]:
                        for ca in affs:
                            if ca["name"] == aa["name"] and _overlap(ca, aa, year):
                                ravi = ravi or {"author_id": cid, "with": au["name"], "institution": ca["name"],
                                                "years": _overlap(ca, aa, year)}
            if not ravi:
                continue
            others = [c for c in order if c != ravi["author_id"]][:2]
            if len(others) < 2:
                continue
            names = {c: state["reports"][c]["candidate_name"] for c in [ravi["author_id"], *others]}
            store.close()
            return {"manuscript_id": mid, "discrepancy": ravi, "reviewers": [ravi["author_id"], *others],
                    "names": names}
        store.close()
        if fallback and plain:
            return plain
        raise RuntimeError(f"no manuscript among the first {MAX_PROBES} fits the declaration demo")
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


def seed(db_path: Path, out: Path | None = None, require_reviewers: bool = True) -> dict:
    """require_reviewers=False (real data, e.g. OpenAlex): when no manuscript fits the declaration demo, seed the
    editors only instead of failing; reviewer accounts can be added later with app.auth.create_user."""
    from app.auth import create_user
    from app.db import Store
    try:
        picked = choose(db_path, fallback=not require_reviewers)
    except RuntimeError:
        if require_reviewers:
            raise
        picked = {"manuscript_id": None, "discrepancy": None, "reviewers": [], "names": {}}
    store = Store(db_path)
    store.execute("DELETE FROM sessions")
    store.execute("DELETE FROM users WHERE username LIKE '%@demo'")
    accounts = []
    for e in DEMO_EDITORS:
        create_user(store, e["username"], e["password"], "editor", e["name"], is_senior=e["is_senior"])
        accounts.append({**e, "role": "editor"})
    for i, (aid, pw) in enumerate(zip(picked["reviewers"], REVIEWER_PASSWORDS), start=1):
        username = f"reviewer{i}@demo"
        create_user(store, username, pw, "reviewer", picked["names"][aid], author_id=aid)
        accounts.append({"username": username, "password": pw, "role": "reviewer", "name": picked["names"][aid],
                         "author_id": aid, "discrepancy_demo": bool(picked["discrepancy"]) and aid == picked["discrepancy"]["author_id"]})
    store.close()
    result = {"demo_manuscript": picked["manuscript_id"], "discrepancy": picked["discrepancy"], "accounts": accounts,
              "note": "Demo accounts for local use only." + (
                  "" if picked["discrepancy"] else " Reviewers are CLEAR candidates of the demo manuscript (no past-institution "
                  "case found for the discrepancy demo)." if picked["reviewers"] else
                  " No manuscript had three CLEAR reviewers: editors only.")}
    if out:
        out.write_text(json.dumps(result, indent=2), encoding="utf-8", newline="\n")
    return result


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Seed demo editor and reviewer accounts.")
    ap.add_argument("--db", help="database path (default: RG_DB_PATH)")
    ap.add_argument("--out", help="accounts file (default: data/demo_users.json)")
    args = ap.parse_args(argv)
    from app.config import get_settings
    db = Path(args.db) if args.db else Path(get_settings().db_path)
    res = seed(db, Path(args.out) if args.out else ROOT / "data" / "demo_users.json")
    print(json.dumps({k: res[k] for k in ("demo_manuscript", "discrepancy")}, indent=2))
    for a in res["accounts"]:
        print(f"  {a['role']:<8} {a['username']:<18} {a['password']:<16} {a['name']}")


if __name__ == "__main__":
    main()
