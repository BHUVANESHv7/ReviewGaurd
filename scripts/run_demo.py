"""Run the full workflow from the command line (no web server needed).

    python -m scripts.run_demo MS-R001                # stops at the approval gate
    python -m scripts.run_demo MS-R001 --years 5      # 5-year co-authorship window
    python -m scripts.run_demo MS-R001 --approve 2    # approve the top 2 and send invitations
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.db import Store  # noqa: E402
from app.jobs import JobManager, run_view  # noqa: E402
from app.observability import run_report  # noqa: E402
from app.schemas import ApproveRequest  # noqa: E402

ICON = {"CLEAR": "ok ", "FLAG": "?? ", "UNVERIFIED": "-- ", "CONFLICT": "XX "}


def show(view: dict) -> None:
    print(f"\nRun {view['run_id']}  status={view['status']}  widen_rounds={view['widen_round']}")
    for w in view["warnings"]:
        print(f"  WARNING: {w}")
    if view["topics"]:
        print(f"  Topics ({view['topics_provider']}): {', '.join(view['topics']['keywords'][:6])}")
    print("\n  Shortlist (CLEAR, ranked):")
    for r in view["shortlist"]:
        print(f"   {r['rank']}. {r['name']:<22} {r['author_id']}  score={r['score']:.3f}  {r['reason'][:90]}")
    reps = view["reports"]
    for cat, label in (("needs_judgment", "Needs editor judgement (FLAG)"), ("unverified", "Unverified"),
                       ("conflicts", "Conflicts"), ("overloaded", "Clear but overloaded")):
        ids = view["categories"].get(cat, [])
        if not ids:
            continue
        print(f"\n  {label}:")
        for cid in ids:
            r = reps[cid]
            first = r["hits"][0] if r["hits"] else None
            why = f"{first['rule_id']}: {first['message']}" if first else f"{r['active_reviews']} active reviews"
            ev = first["evidence"][0]["text"] if first and first["evidence"] else ""
            print(f"   {ICON[r['verdict']]}{r['candidate_name']:<22} {cid:<14} {why}")
            if ev:
                print(f"       evidence: {ev[:110]}")
    if view["invitations"]:
        print("\n  Invitations:")
        for i in view["invitations"]:
            print(f"   {i['reviewer_id']}  {i['status']}  {i['invitation_id']}")
    for e in view["send_errors"]:
        print(f"   send error: {e}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("manuscript_id")
    ap.add_argument("--years", type=int, default=None, help="co-authorship window override")
    ap.add_argument("--approve", type=int, default=0, help="approve the top N and send")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    store = Store(get_settings().db_path)
    jm = JobManager(store)
    overrides = {"coauthor_window_years": args.years} if args.years else {}
    # the command line has no editor to confirm topics: use them as extracted
    run_id = jm.create_run(args.manuscript_id, {"topics": {"require_confirmation": False}, **overrides})
    await jm.execute(run_id)
    view = run_view(store, run_id)
    if args.approve and view["status"] == "awaiting_approval":
        ids = [r["author_id"] for r in view["shortlist"][: args.approve]]
        jm.approve(run_id, ApproveRequest(reviewer_ids=ids, editor="cli-editor"))
        await jm.execute(run_id)
        view = run_view(store, run_id)
    if args.json:
        print(json.dumps(view, indent=2, default=str))
    else:
        show(view)
        t = run_report(store, run_id)["totals"]
        print(f"\n  Report: {t['tool_calls']} tool calls, {t['tool_retries']} retries, {t['llm_calls']} LLM calls, "
              f"{t['input_tokens']}+{t['output_tokens']} tokens, ${t['cost_usd']}, {t['wall_seconds']}s")


if __name__ == "__main__":
    asyncio.run(main())
