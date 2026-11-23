"""Scripted reviewer replies for the realistic dataset (the app's mock inbox, table scripted_replies).

When the editor invites a reviewer, editorial-mcp delivers the scripted reply the first time replies are checked,
so the invitations page and declaration reconciliation work on this data. Replies are planned from the latent
truth (ground truth), for every record of a person who is relevant to the manuscript or truly linked to an author:

* truly conflicted or flagged (oracle CONFLICT / FLAG): accepts and declares the link half the time
  (co-authorship for R1/R4, institution for R2/R3, naming the author), otherwise declares nothing;
* otherwise: declares nothing, or now and then a relationship publication data cannot show (a former PhD
  supervisor, a personal relationship);
* about 8% decline.

Uses its own random stream, after the data is built, so the scholarly data and every verdict are unchanged.
"""
from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path

DECLINE = 0.08
DECLARE_TRUE_LINK = 0.5
OUTSIDE_DATA = 0.06


def plan(gt: dict, seed: int) -> list[tuple[str, str, int, str | None]]:
    """Rows (manuscript_id, record_id, accepted, declaration JSON or None), deterministic for a seed."""
    rng = random.Random(f"replies-{seed}")
    by_person: dict[str, list[str]] = {}
    for rid, pid in sorted(gt["record_person"].items()):
        by_person.setdefault(pid, []).append(rid)
    rows = []
    for mid in sorted(gt["manuscripts"]):
        m = gt["manuscripts"][mid]
        labels = m["labels@3"]
        given = m["given"]
        author_names = [given[p]["name"] for p in m["authors"] if p in given]
        people = {p for p, grade in m["relevance"].items() if grade >= 1}
        people |= {lab["person"] for lab in labels.values() if lab.get("person")}
        for pid in sorted(people):
            if pid in m["authors"]:
                continue
            for rid in by_person.get(pid, []):
                if rng.random() < DECLINE:
                    rows.append((mid, rid, 0, None))
                    continue
                lab = labels.get(rid, {})
                items = []
                if lab.get("expected") in ("CONFLICT", "FLAG") and rng.random() < DECLARE_TRUE_LINK:
                    rules = set(lab.get("rules", []))
                    with_ = [given[p]["name"] for p in lab.get("with_authors", []) if p in given]
                    items.append({"type": "coauthorship" if rules & {"R1", "R4"} else "institution",
                                  "author_name": with_[0] if with_ else None, "year": None, "note": ""})
                elif author_names and rng.random() < OUTSIDE_DATA:
                    kind = rng.choice(["advisor_student", "personal"])
                    items.append({"type": kind, "author_name": rng.choice(author_names), "year": None,
                                  "note": "Former PhD supervisor" if kind == "advisor_student" else "Close friend"})
                decl = {"reviewer_id": rid, "none_declared": not items, "items": items}
                rows.append((mid, rid, 1, json.dumps(decl, sort_keys=True)))
    return rows


def write(db_path: Path | str, gt: dict) -> int:
    rows = plan(gt, gt["seed"])
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM scripted_replies")
        conn.executemany("INSERT INTO scripted_replies VALUES (?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return len(rows)
