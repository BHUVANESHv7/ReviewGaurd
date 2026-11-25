"""Evaluation: does it work, and is it better than keyword-only matching?

1. Conflict detection vs planted ground truth (all manuscripts, 3- and 5-year policy).
2. Shortlist safety vs a keyword-only baseline (top-5 by expertise, no screening).
3. Retrieval quality: TF-IDF vs BM25 vs hybrid RRF (nDCG@10, P@10).
4. Parallel vs sequential vetting time (simulated 50 ms tool latency).
5. Fault tolerance: 30% transient tool errors.
6. Declaration reconciliation: planted reviewer replies vs ground truth, end to end, a paper published
   after the run, re-check lookups failing, and the coverage it yields.

    python -m scripts.evaluate                        # the realistic dataset (the app's data), scored by the
                                                      # independent oracle -> reports/evaluation_realistic.md
    python -m scripts.evaluate --dataset planted      # sections 1-6 above on the planted test fixture
                                                      # (tests/fixtures) -> reports/evaluation.md / .json
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# The evaluation is offline and deterministic: never read the developer's .env (LLM keys would change the topics,
# hence the candidates, and send data out). Set before anything imports app.config.
os.environ["RG_ENV_FILE"] = str(ROOT / "tests" / "no-such.env")
for _key in ("GEMINI_API_KEY", "OPENAI_API_KEY"):
    os.environ.pop(_key, None)

from tests.fixtures.planted_data import build  # noqa: E402

VERDICTS = ["CLEAR", "FLAG", "UNVERIFIED", "CONFLICT"]
HEADLESS = {"topics": {"require_confirmation": False}}  # no editor here: topics are used as extracted


def fresh_env(tmp: Path, template: Path, name: str) -> Path:
    db = tmp / f"{name}.db"
    shutil.copy(template, db)
    os.environ["RG_DB_PATH"] = str(db)
    os.environ["RG_OUTBOX_DIR"] = str(tmp / "outbox")
    return db


def expected(gt: dict, ms_id: str, cid: str, years: int) -> str:
    lab = gt[ms_id]["labels"].get(cid)
    if lab:
        return lab[f"verdict@{years}"]
    if cid in gt.get("_global_unverified", []):
        return "UNVERIFIED"
    if gt[ms_id].get("unresolved_author"):
        return "UNVERIFIED"
    return "CLEAR"


async def run_gate(ms_id: str, overrides: dict | None = None, server_env: dict | None = None):
    from app.config import get_settings
    from app.db import Store
    from app.jobs import JobManager, run_view
    store = Store(get_settings().db_path)
    jm = JobManager(store, server_env=server_env or {})
    rid = jm.create_run(ms_id, {**HEADLESS, **(overrides or {})})
    await jm.execute(rid)
    return store, rid, run_view(store, rid)


def eval_conflicts(gt: dict, tmp: Path, template: Path) -> dict:
    out = {}
    for years in (3, 5):
        confusion = Counter()
        planted_total = planted_ok = 0
        unsafe = []
        base_bad = rg_bad = base_n = rg_n = 0
        for ms_id in sorted(k for k in gt if not k.startswith("_")):
            fresh_env(tmp, template, f"c{years}{ms_id}")
            store, rid, v = asyncio.run(run_gate(ms_id, {"coauthor_window_years": years}))
            for cid, r in v["reports"].items():
                exp = expected(gt, ms_id, cid, years)
                confusion[(exp, r["verdict"])] += 1
                if exp != "CLEAR" and r["verdict"] == "CLEAR":
                    unsafe.append((ms_id, cid, exp))
            for cid, lab in gt[ms_id]["labels"].items():
                if lab["case"] == "bridge":
                    continue
                planted_total += 1
                if v["reports"].get(cid, {}).get("verdict") == lab[f"verdict@{years}"]:
                    planted_ok += 1
            # baseline: top-5 by search rank, no screening, no workload check
            ranked = sorted((c for c in v["candidates"].items() if "search" in c[1]["sources"]),
                            key=lambda kv: -kv[1]["expertise"])[:5]
            for cid, _ in ranked:
                base_n += 1
                if expected(gt, ms_id, cid, years) != "CLEAR" or v["reports"][cid]["overloaded"]:
                    base_bad += 1
            for s in v["shortlist"]:
                rg_n += 1
                if expected(gt, ms_id, s["author_id"], years) != "CLEAR" or v["reports"][s["author_id"]]["overloaded"]:
                    rg_bad += 1
            store.close()
        total = sum(confusion.values())
        correct = sum(n for (e, p), n in confusion.items() if e == p)
        out[f"{years}y"] = {
            "candidates_vetted": total, "accuracy": round(correct / total, 4),
            "planted_cases_correct": f"{planted_ok}/{planted_total}",
            "unsafe_misses": unsafe,
            "confusion": {e: {p: confusion[(e, p)] for p in VERDICTS} for e in VERDICTS},
            "baseline_top5_problematic": f"{base_bad}/{base_n}",
            "reviewguard_shortlist_problematic": f"{rg_bad}/{rg_n}",
        }
    return out


def eval_retrieval(tmp: Path, template: Path) -> dict:
    from app.db import connect
    from mcp_servers.authors_mcp.expertise import ExpertiseIndex
    db = fresh_env(tmp, template, "retrieval")
    conn = connect(db)
    idx = ExpertiseIndex(conn)
    titles: dict[str, list[str]] = {}
    for r in conn.execute("SELECT s.author_id, lower(w.title) t FROM authorships s JOIN works w ON w.id=s.work_id"):
        titles.setdefault(r["author_id"], []).append(r["t"])
    res = {m: {"ndcg@10": [], "p@10": []} for m in ("tfidf", "bm25", "hybrid")}
    for m in conn.execute("SELECT id, title, abstract, keywords FROM manuscripts"):
        method, task = [k.lower() for k in json.loads(m["keywords"])]
        ms_names = {r["name"] for r in conn.execute("SELECT name FROM manuscript_authors WHERE manuscript_id=?",
                                                    (m["id"],))}
        exclude = {a for a, n in idx.names.items() if n in ms_names}

        def rel(aid: str) -> int:
            ts = titles.get(aid, [])
            both = sum(1 for t in ts if method in t and task in t)
            return 2 if both >= 2 else (1 if any(method in t or task in t for t in ts) else 0)

        ideal = sorted((rel(a) for a in idx.author_ids if a not in exclude), reverse=True)[:10]
        idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal)) or 1
        q = f"{m['title']} {method} {task} {m['abstract']}"
        for meth in res:
            hits = idx.search(q, 10, exclude, meth)
            gains = [rel(h.author_id) for h in hits]
            dcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))
            res[meth]["ndcg@10"].append(dcg / idcg)
            res[meth]["p@10"].append(sum(1 for g in gains if g == 2) / 10)
    conn.close()
    return {m: {k: round(sum(v) / len(v), 4) for k, v in d.items()} for m, d in res.items()}


def eval_parallel(tmp: Path, template: Path) -> dict:
    out = {}
    lat = {"RG_FAULTS": "get_author=latency:0.05,get_coauthors=latency:0.05,get_affiliations=latency:0.05,"
                        "get_reviewer_load=latency:0.05"}
    for conc in (1, 5, 10):
        fresh_env(tmp, template, f"par{conc}")
        store, rid, v = asyncio.run(run_gate("MS-001", {"vetting_concurrency": conc}, lat))
        row = store.one("SELECT data FROM events WHERE run_id=? AND type='node_end' AND agent='vet_candidates'",
                        (rid,))
        out[f"concurrency_{conc}"] = {"vet_seconds": round(json.loads(row["data"])["duration_ms"] / 1000, 2),
                                      "candidates": len(v["reports"])}
        store.close()
    return out


def eval_faults(gt: dict, tmp: Path, template: Path) -> dict:
    fresh_env(tmp, template, "faults")
    env = {"RG_FAULTS": "get_affiliations=error:0.3,get_coauthors=error:0.3", "RG_FAULT_SEED": "11"}
    store, rid, v = asyncio.run(run_gate("MS-001", {}, env))
    calls = store.one("SELECT COUNT(*) n, SUM(attempts-1) retries, SUM(1-ok) failed FROM tool_calls WHERE run_id=?",
                      (rid,))
    wrong = [cid for cid, r in v["reports"].items() if r["verdict"] != expected(gt, "MS-001", cid, 3)]
    unsafe = [cid for cid in wrong if v["reports"][cid]["verdict"] == "CLEAR"]
    store.close()
    return {"status": v["status"], "tool_calls": calls["n"], "retries": calls["retries"],
            "calls_failed_after_retries": calls["failed"], "verdicts_differing_from_truth": len(wrong),
            "of_which_unsafe_clear": len(unsafe)}


JUSTIFY = "Evaluation: accepted to test reconciliation of this reviewer's declaration."


def eval_reconciliation(gt: dict, tmp: Path, template: Path) -> dict:
    from app.conflict.coverage import journal_coverage
    from app.conflict.reconcile import reconcile
    from app.config import get_settings
    from app.db import Store
    from app.jobs import JobManager, run_view
    from app.schemas import ApproveRequest, ConflictReport, Declaration, Policy

    replies = {(ms, rid): r for ms, v in gt.items() if not ms.startswith("_") for rid, r in v.get("replies", {}).items()}
    ms_ids = sorted({ms for ms, _ in replies})
    out = {}
    for years in (3, 5):
        outcome_ok = status_ok = n_pure = 0
        e2e_ok = e2e_n = 0
        unsafe: list = []          # an expected undeclared link shown as consistent
        not_invitable: list = []
        late_caught = late_n = 0
        fallback_unsafe = fallback_n = 0
        rows: list[dict] = []
        for ms_id in ms_ids:
            fresh_env(tmp, template, f"rec{years}{ms_id}")
            store = Store(get_settings().db_path)
            jm = JobManager(store)
            rid = jm.create_run(ms_id, {**HEADLESS, "coauthor_window_years": years})
            asyncio.run(jm.execute(rid))
            v = run_view(store, rid)
            policy = Policy.model_validate(v["policy"])
            year = store.one("SELECT submitted_year FROM manuscripts WHERE id=?", (ms_id,))["submitted_year"]
            mine = {cid: r for (m, cid), r in replies.items() if m == ms_id}
            scripted = {r["reviewer_id"]: r for r in store.query(
                "SELECT reviewer_id, declaration FROM scripted_replies WHERE manuscript_id=?", (ms_id,))}
            # (a) outcome accuracy: every accepted reply against this window's report
            for cid, exp in mine.items():
                if not exp["accepted"]:
                    continue
                want = exp[f"expected@{years}"]
                rec = reconcile(Declaration.model_validate_json(scripted[cid]["declaration"]),
                                ConflictReport.model_validate(v["reports"][cid]), submitted_year=year, policy=policy)
                n_pure += 1
                outcome_ok += sorted(i.outcome.value for i in rec.items) == want["outcomes"]
                status_ok += rec.status == want["status"]
                if "undeclared" in want["outcomes"] and rec.status == "consistent":
                    unsafe.append((years, ms_id, cid, "pure"))
            # (b) end to end: invite every invitable planted reviewer, then reconcile through the service
            invitable = [c for c in mine if v["reports"][c]["verdict"] != "CONFLICT"]
            not_invitable += [(ms_id, c, mine[c]["case"]) for c in mine if c not in invitable]
            if not invitable:
                store.close()
                continue
            over = [c for c in invitable if v["reports"][c]["verdict"] in ("FLAG", "UNVERIFIED")]
            jm.approve(rid, ApproveRequest(reviewer_ids=invitable, override_ids=over, editor="evaluation",
                                           justifications={c: JUSTIFY for c in over}))
            asyncio.run(jm.execute(rid))
            got = {r["reviewer_id"]: r for r in asyncio.run(jm.reconcile(rid, "evaluation"))["reviewers"]}
            for cid in invitable:
                exp, r = mine[cid], got[cid]
                e2e_n += 1
                if not exp["accepted"]:
                    e2e_ok += r["reply"] == "declined"
                    continue
                st = r["reconciliation"]["status"]
                e2e_ok += st == exp[f"expected@{years}"]["status"]
                if "undeclared" in exp[f"expected@{years}"]["outcomes"] and st == "consistent":
                    unsafe.append((years, ms_id, cid, "end_to_end"))
            rows += [{"run_id": c["run_id"], "manuscript_id": ms_id, "reconciliation": json.loads(c["result"]),
                      "checked_at": c["checked_at"]}
                     for c in store.query("SELECT run_id, result, checked_at FROM reconciliations WHERE run_id=?",
                                          (rid,))]
            # (c) re-check lookups failing: falls back to the invitation report, never to a softer answer
            broken = JobManager(store, server_env={
                "RG_FAULTS": "get_coauthors=permanent:1,get_affiliations=permanent:1"})
            fb = {r["reviewer_id"]: r for r in asyncio.run(broken.reconcile(rid, "evaluation"))["reviewers"]}
            for cid in invitable:
                if not mine[cid]["accepted"]:
                    continue
                fallback_n += 1
                if "undeclared" in mine[cid][f"expected@{years}"]["outcomes"] and \
                        fb[cid]["reconciliation"]["status"] == "consistent":
                    fallback_unsafe += 1
            # (d) a joint paper with a manuscript author appears after the run, for reviewers who declared nothing
            late = [c for c in invitable if mine[c]["accepted"]
                    and json.loads(scripted[c]["declaration"])["none_declared"]
                    and mine[c][f"expected@{years}"]["status"] == "consistent"]
            author = gt[ms_id]["author_ids"][0]
            for i, cid in enumerate(late):
                wid = f"WLATE{years}{i}"
                store.execute("INSERT INTO works VALUES (?,?,?,?,?,?)",
                              (wid, "A paper published after the run", "", year, f"10.5555/{wid}", gt[ms_id]["topic"]))
                store.execute("INSERT INTO authorships VALUES (?,?,?)", (wid, cid, 0))
                store.execute("INSERT INTO authorships VALUES (?,?,?)", (wid, author, 1))
            if late:
                after = {r["reviewer_id"]: r for r in asyncio.run(jm.reconcile(rid, "evaluation"))["reviewers"]}
                for cid in late:
                    late_n += 1
                    rec = after[cid]["reconciliation"]
                    caught = rec["status"] == "needs_attention" and rec["verdict"] == "CONFLICT"
                    late_caught += caught
                    if not caught:
                        unsafe.append((years, ms_id, cid, "late_paper"))
            store.close()
        cov = journal_coverage(rows)
        out[f"{years}y"] = {
            "replies_checked": n_pure, "outcomes_correct": f"{outcome_ok}/{n_pure}",
            "status_correct": f"{status_ok}/{n_pure}", "end_to_end_correct": f"{e2e_ok}/{e2e_n}",
            "not_invitable": not_invitable, "late_conflicts_caught": f"{late_caught}/{late_n}",
            "lookup_failure_softened": f"{fallback_unsafe}/{fallback_n}",
            "undeclared_shown_consistent": unsafe,
            "coverage": {k: cov[k] for k in ("reviewers_reconciled", "detectable_declared", "confirmed_by_data",
                                             "blind_spots", "undeclared_found", "outside_policy", "outside_data")},
        }
    return out

def to_markdown(r: dict) -> str:
    L = ["# ReviewGuard evaluation", "",
         "Test fixture with planted conflicts (`tests/fixtures/planted_data.py`, seed 42): every case has one known "
         "verdict, so each rule is checked exactly. Offline LLM fallback. "
         "Numbers come from `python -m scripts.evaluate --dataset planted`.", ""]
    L += ["## 1. Conflict detection vs ground truth", "",
          "| Policy | Candidates vetted | Verdict accuracy | Planted cases correct | Unsafe misses (non-clear marked CLEAR) |",
          "|---|---|---|---|---|"]
    for k, v in r["conflicts"].items():
        L.append(f"| {k} window | {v['candidates_vetted']} | {v['accuracy']:.1%} | {v['planted_cases_correct']} | "
                 f"{len(v['unsafe_misses'])} |")
    L += ["", "Confusion matrix, 3-year policy (rows = expected, columns = predicted):", "",
          "| expected \\ predicted | " + " | ".join(VERDICTS) + " |", "|---|" + "---|" * 4]
    for e in VERDICTS:
        L.append(f"| {e} | " + " | ".join(str(r["conflicts"]["3y"]["confusion"][e][p]) for p in VERDICTS) + " |")
    L += ["", "## 2. Shortlist safety vs keyword-only baseline", "",
          "Problematic = has a conflict, flag or unverified identity per ground truth, or is overloaded.", "",
          "| Policy | Keyword-only top-5 | ReviewGuard shortlist |", "|---|---|---|"]
    for k, v in r["conflicts"].items():
        L.append(f"| {k} | {v['baseline_top5_problematic']} problematic | "
                 f"{v['reviewguard_shortlist_problematic']} problematic |")
    L += ["", "## 3. Expertise retrieval (8 manuscripts)", "",
          "Graded relevance: 2 = two or more papers on the manuscript's exact method and task; 1 = any paper on "
          "either; 0 = none.", "", "| Method | nDCG@10 | P@10 (grade 2) |", "|---|---|---|"]
    for m, v in r["retrieval"].items():
        L.append(f"| {m} | {v['ndcg@10']:.3f} | {v['p@10']:.3f} |")
    L += ["", "## 4. Parallel vetting (50 ms simulated latency per lookup)", "",
          "| Concurrency | Vetting time (s) | Candidates |", "|---|---|---|"]
    for k, v in r["parallel"].items():
        L.append(f"| {k.split('_')[1]} | {v['vet_seconds']} | {v['candidates']} |")
    f = r["faults"]
    L += ["", "## 5. Fault tolerance (30% transient errors on two tools)", "",
          f"Run status: **{f['status']}**. {f['tool_calls']} tool calls, {f['retries']} retries, "
          f"{f['calls_failed_after_retries']} calls still failed after retries. "
          f"{f['verdicts_differing_from_truth']} verdicts differ from ground truth, "
          f"{f['of_which_unsafe_clear']} of them unsafe (wrongly CLEAR).", "",
          "## 6. Declaration reconciliation", "",
          "Planted reviewer replies (`scripted_replies`, expected outcomes hand-written in `ground_truth.json`). "
          "Outcomes: each declared item and each detected relationship classified as confirmed, undeclared, data gap, "
          "outside the policy window or outside publication data. End to end: every invitable planted reviewer is "
          "invited, then replies are fetched, re-checked on current data and reconciled by the same service the API "
          "uses. Late paper: a joint paper with a manuscript author is added after the run for reviewers who declared "
          "nothing. Lookup failure: reconciled again with co-author and affiliation lookups failing.", "",
          "| Policy | Outcomes correct | Status correct | End to end | Late conflicts caught | "
          "Undeclared shown as consistent | Lookup failure softened a result |",
          "|---|---|---|---|---|---|---|"]
    for k, v in r["reconciliation"].items():
        L.append(f"| {k} | {v['outcomes_correct']} | {v['status_correct']} | {v['end_to_end_correct']} | "
                 f"{v['late_conflicts_caught']} | {len(v['undeclared_shown_consistent'])} | "
                 f"{v['lookup_failure_softened']} |")
    L += ["", "Coverage from the reconciled declarations (end to end):", "",
          "| Policy | Reviewers | Declared, should be in our data | Confirmed by our data | Blind spots | "
          "Undeclared links | Outside policy window | Outside our data |", "|---|---|---|---|---|---|---|---|"]
    for k, v in r["reconciliation"].items():
        c = v["coverage"]
        L.append(f"| {k} | {c['reviewers_reconciled']} | {c['detectable_declared']} | {c['confirmed_by_data']} | "
                 f"{c['blind_spots']} | {c['undeclared_found']} | {c['outside_policy']} | {c['outside_data']} |")
    for k, v in r["reconciliation"].items():
        if v["not_invitable"]:
            L += ["", f"Not invitable at {k} (CONFLICT under that policy, so checked without inviting): "
                  + "; ".join(f"{m} {c} ({case})" for m, c, case in v["not_invitable"]) + "."]
    L += ["",
          "## Limitations", "",
          "- Ground truth is synthetic: it proves the rules and plumbing behave as specified, not that real-world "
          "author data is clean. Real data adds name-disambiguation and affiliation errors.",
          "- Retrieval relevance is defined from paper titles, which favours lexical methods.",
          "- Conflicts that are not in publication data (advisor, friendship, competing grants) are not detected "
          "by the rules; they only surface when a reviewer declares them (section 6).",
          "- Reviewer replies are scripted: they test the reconciliation logic and plumbing, not how honestly real "
          "reviewers declare.", ""]
    return "\n".join(L)


# ======================================================================= realistic ==
REALISTIC_SEED, REALISTIC_AUTHORS = 42, 5000
CATEGORIES = ["correct", "safe_imprecise", "downgraded", "upgraded", "unsafe_miss", "false_alarm", "cautious",
              "imprecise"]


def eval_realistic(tmp: Path, limit: int | None = None, seed: int = REALISTIC_SEED, parallel: int = 1,
                   policy: dict | None = None, link: bool = False) -> dict:
    """Run every manuscript at 3 and 5 years and score it against the oracle. `parallel` runs that many
    manuscripts at once (per-run seconds are then measured from each run's own events). `link` runs the
    record-linkage job first (data/link_records) and scores the links against the true record owners."""
    from app.config import get_settings
    from app.db import Store, connect
    from app.jobs import JobManager, run_view
    from data import realistic
    from data.oracle import score
    from mcp_servers.authors_mcp.expertise import ExpertiseIndex

    db, gtp = tmp / "realistic.db", tmp / "realistic.json"
    t0 = time.time()
    realistic.build(db, gtp, seed=seed, authors=REALISTIC_AUTHORS)
    gen_seconds = round(time.time() - t0, 1)
    gt = json.loads(gtp.read_text(encoding="utf-8"))
    rp = gt["record_person"]
    os.environ["RG_DB_PATH"] = str(db)          # runs stop at the approval gate and never change scholarly data,
    os.environ["RG_OUTBOX_DIR"] = str(tmp / "outbox")  # so every run can share one database
    os.environ["RG_INDEX_CACHE"] = "1"                 # authors-mcp reuses the expertise index between runs
    os.environ["RG_MAX_CONCURRENT_RUNS"] = str(parallel)
    # Harness setting, not app behaviour: with many runs at once a server's first search (loading the index)
    # can exceed the app's 5 s tool timeout, which would fail runs for reasons unrelated to what is measured.
    os.environ["RG_TOOL_TIMEOUT"] = "30"
    from mcp_servers.authors_mcp.expertise import cached_index
    conn = connect(db)  # build the index once, before parallel runs (servers then only load it)
    try:
        cached_index(conn, Path(str(db) + ".expertise-index.pkl"))
    finally:
        conn.close()

    out: dict = {"dataset": {**gt["stats"], "generation_seconds": gen_seconds, "seed": gt["seed"],
                             "noise_counts": gt["noise_counts"], "noise_rates": gt["noise_rates"]}}
    if link:
        from data.link_records import run as link_records
        from data.oracle import score_linkage
        t1 = time.time()
        counts = link_records(db)
        conn = connect(db)
        try:
            links = [tuple(r) for r in conn.execute(
                "SELECT author_id, linked_id, strength FROM record_links WHERE author_id < linked_id")]
        finally:
            conn.close()
        out["linkage"] = {**counts, "seconds": round(time.time() - t1, 1),
                          "score": score_linkage(links, rp, gt["noise"])}
    for years in (3, 5):
        cats, cats_nc = Counter(), Counter()
        by_expected: dict[str, Counter] = {}
        misses: dict[str, list] = {}
        alarms: Counter = Counter()
        consortium = Counter()
        base_bad = rg_bad = base_n = rg_n = base_bad_nc = rg_bad_nc = 0
        seconds, statuses, widened, injection = [], Counter(), Counter(), []
        ident = Counter()
        via_link: Counter = Counter()  # candidates with a hit found through a linked record, by score category
        store = Store(get_settings().db_path)
        jm = JobManager(store)
        mids = sorted(gt["manuscripts"])[:limit]
        rids = {mid: jm.create_run(mid, {**HEADLESS, **(policy or {}), "coauthor_window_years": years}) for mid in mids}

        async def run_all() -> None:
            await asyncio.gather(*(jm.execute(rids[mid]) for mid in mids))
        asyncio.run(run_all())
        for mid in mids:
            m = gt["manuscripts"][mid]
            labels = m[f"labels@{years}"]
            rid = rids[mid]
            ev = store.query("SELECT ts, type, data FROM events WHERE run_id=? ORDER BY id", (rid,))
            started = next((e["ts"] for e in ev if e["type"] == "status" and '"running"' in e["data"]), ev[0]["ts"])
            seconds.append(ev[-1]["ts"] - started)
            v = run_view(store, rid)
            # author identification: which true authors the system resolved, and any record of someone else
            ctx = json.loads(store.one("SELECT state FROM runs WHERE id=?", (rid,))["state"]).get("ms_context", {})
            resolved = [a["author_id"] for a in ctx.get("authors", [])]
            true = set(m["authors"])
            found = {rp.get(r) for r in resolved}
            ident["authors"] += len(true)
            ident["identified"] += len(true & found)
            ident["wrong_person_records"] += sum(1 for r in resolved if rp.get(r) not in true)
            ident["unresolved_names"] += len(ctx.get("unresolved_authors", []))
            ident["manuscripts_with_unresolved_author"] += bool(ctx.get("unresolved_authors"))
            statuses[v["status"]] += 1
            widened[(m["kind"], v["widen_round"] > 0)] += 1
            if m["injection"]:
                injection.append({"manuscript": mid, "position": m["injection"]["position"],
                                  "detected": v["injection_detected"], "text": m["injection"]["text"][:60]})

            def label(cid: str) -> dict:
                if cid in labels:
                    return labels[cid]
                if cid.startswith("unresolved:"):
                    return {"expected": "UNIDENTIFIABLE", "reasons": ["unknown_person"], "rules": [],
                            "consortium_only": False}
                return {"expected": "CLEAR", "reasons": [], "rules": [], "consortium_only": False}

            for cid, r in v["reports"].items():
                lab = label(cid)
                c = score(lab["expected"], r["verdict"])
                cats[c] += 1
                by_expected.setdefault(lab["expected"], Counter())[r["verdict"]] += 1
                if not lab["consortium_only"]:
                    cats_nc[c] += 1
                else:
                    consortium[r["verdict"]] += 1
                if c == "unsafe_miss":
                    for why in (lab["reasons"] or ["no recorded noise"]):
                        misses.setdefault(why, []).append(
                            {"manuscript": mid, "candidate": cid, "person": rp.get(cid), "expected": lab["expected"],
                             "rules": lab["rules"], "consortium_only": lab["consortium_only"]})
                if c == "false_alarm":
                    alarms[",".join(sorted({h["rule_id"] for h in r["hits"]})) or "none"] += 1
                if any("linked record" in h["message"] for h in r["hits"]):
                    via_link[c] += 1

            def bad(cid: str, nc: bool = False) -> bool:
                lab = label(cid)
                if nc and lab["consortium_only"]:
                    return v["reports"][cid]["overloaded"]
                return lab["expected"] != "CLEAR" or v["reports"][cid]["overloaded"]

            ranked = sorted((c for c in v["candidates"].items() if "search" in c[1]["sources"]),
                            key=lambda kv: -kv[1]["expertise"])[:5]
            for cid, _ in ranked:
                base_n += 1
                base_bad += bad(cid)
                base_bad_nc += bad(cid, True)
            for sl in v["shortlist"]:
                rg_n += 1
                rg_bad += bad(sl["author_id"])
                rg_bad_nc += bad(sl["author_id"], True)
        store.close()
        total = sum(cats.values())
        out[f"{years}y"] = {
            "candidates_scored": total, "categories": dict(cats), "categories_excluding_consortium_only": dict(cats_nc),
            "rates": {k: round(cats[k] / total, 4) for k in CATEGORIES if total},
            "unsafe_miss_rate_given_true_conflict_or_flag": round(
                cats["unsafe_miss"] / max(1, sum(n for e, cnt in by_expected.items() if e in ("CONFLICT", "FLAG")
                                                 for n in cnt.values())), 4),
            "false_alarm_rate_given_true_clear": round(
                cats["false_alarm"] / max(1, sum(by_expected.get("CLEAR", Counter()).values())), 4),
            "confusion": {e: dict(c) for e, c in sorted(by_expected.items())},
            "unsafe_misses_by_reason": {k: {"count": len(v), "examples": v[:5]}
                                        for k, v in sorted(misses.items(), key=lambda kv: -len(kv[1]))},
            "false_alarms_by_rules_fired": dict(alarms.most_common()),
            "consortium_only_candidates": dict(consortium),
            "baseline_top5_problematic": f"{base_bad}/{base_n}", "reviewguard_shortlist_problematic": f"{rg_bad}/{rg_n}",
            "baseline_top5_problematic_excl_consortium": f"{base_bad_nc}/{base_n}",
            "reviewguard_shortlist_problematic_excl_consortium": f"{rg_bad_nc}/{rg_n}",
            "run_status": dict(statuses), "widened_by_kind": {f"{k}|{w}": n for (k, w), n in sorted(widened.items())},
            "injection": injection, "author_identification": dict(ident),
            "hits_via_linked_record": dict(via_link),
            "seconds_per_manuscript": {"mean": round(sum(seconds) / len(seconds), 2),
                                       "median": round(sorted(seconds)[len(seconds) // 2], 2),
                                       "max": round(max(seconds), 2)},
        }

    # retrieval against the latent relevance (cosine of topic mixes), not title strings
    conn = connect(db)
    t1 = time.time()
    idx = ExpertiseIndex(conn)
    out["index_build_seconds"] = round(time.time() - t1, 2)
    res = {m: {"ndcg@10": [], "p@10": []} for m in ("tfidf", "bm25", "hybrid")}
    q_seconds = []
    for row in conn.execute("SELECT id, title, abstract, keywords FROM manuscripts ORDER BY id"):
        m = gt["manuscripts"][row["id"]]
        rel = m["relevance"]
        method, task = json.loads(row["keywords"])
        exclude = {r for r, p in rp.items() if p in set(m["authors"])}
        ideal = sorted(rel.values(), reverse=True)[:10]
        idcg = sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(ideal)) or 1
        q = f"{row['title']} {method} {task} {row['abstract']}"
        for meth in res:
            t2 = time.time()
            hits = idx.search(q, 10, exclude, meth)
            q_seconds.append(time.time() - t2)
            gains = [rel.get(rp.get(h.author_id), 0) for h in hits]
            res[meth]["ndcg@10"].append(sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains)) / idcg)
            res[meth]["p@10"].append(sum(1 for g in gains if g == 2) / 10)
    conn.close()
    out["retrieval"] = {m: {k: round(sum(v) / len(v), 4) for k, v in d.items()} for m, d in res.items()}
    out["search_seconds_per_query"] = round(sum(q_seconds) / len(q_seconds), 3)
    return out


def realistic_markdown(r: dict) -> str:
    d = r["dataset"]
    L = ["# ReviewGuard evaluation: realistic dataset", "",
         f"Generated by `python -m data.generate_sample --seed {d['seed']}` "
         f"({d['persons']} true people, {d['records']} author records, {d['institutions']} institutions, "
         f"{d['papers']} papers incl. {d['consortium_papers']} consortium papers, {d['manuscripts']} manuscripts, "
         f"{d['suggestions']} suggested reviewers; generated in {d['generation_seconds']} s). Expected verdicts come "
         "from `data/oracle.py`, which works on the true world and does not import the conflict rules. Offline LLM "
         "fallback. Numbers come from `python -m scripts.evaluate --dataset realistic`.", "",
         "Noise injected (and logged): " + ", ".join(f"{k} {v}" for k, v in d["noise_counts"].items()) + ".", "",
         "## 1. Verdicts vs the oracle", "",
         "Every candidate the system vetted, scored against the oracle. *Unsafe miss*: a true conflict or flag "
         "shown as CLEAR. *Safe but imprecise*: a true conflict or flag shown as UNVERIFIED. *Cautious*: a true "
         "clear shown as UNVERIFIED. *Downgraded*: CONFLICT shown as FLAG (still needs an override). "
         "*False alarm*: a true clear shown as CONFLICT or FLAG.", "",
         "| Policy | Candidates | Exact | Unsafe miss | Safe but imprecise | Downgraded | Upgraded | False alarm | Cautious |",
         "|---|---|---|---|---|---|---|---|---|"]
    for k in ("3y", "5y"):
        v = r[k]
        rt = v["rates"]
        L.append(f"| {k} | {v['candidates_scored']} | {rt.get('correct', 0):.1%} | **{rt.get('unsafe_miss', 0):.1%}** "
                 f"({v['categories'].get('unsafe_miss', 0)}) | {rt.get('safe_imprecise', 0):.1%} | "
                 f"{rt.get('downgraded', 0):.1%} | {rt.get('upgraded', 0):.1%} | {rt.get('false_alarm', 0):.1%} "
                 f"({v['categories'].get('false_alarm', 0)}) | {rt.get('cautious', 0):.1%} |")
    L += ["", "| Policy | Unsafe misses among true conflicts/flags | False alarms among true clears |", "|---|---|---|"]
    for k in ("3y", "5y"):
        v = r[k]
        L.append(f"| {k} | {v['unsafe_miss_rate_given_true_conflict_or_flag']:.1%} | "
                 f"{v['false_alarm_rate_given_true_clear']:.1%} |")
    for k in ("3y", "5y"):
        v = r[k]
        L += ["", f"Confusion, {k} (rows = oracle, columns = system):", "",
              "| oracle \\ system | CLEAR | FLAG | UNVERIFIED | CONFLICT |", "|---|---|---|---|---|"]
        for e, c in v["confusion"].items():
            L.append(f"| {e} | " + " | ".join(str(c.get(p, 0)) for p in ("CLEAR", "FLAG", "UNVERIFIED", "CONFLICT")) + " |")
    L += ["", "## 2. Unsafe misses by possible reason", "",
          "Reasons come from the generator's noise log (a miss can have several). *no recorded noise* means the data "
          "was clean for that relationship, so the miss comes from how the system works, not from the data."]
    for k in ("3y", "5y"):
        L += ["", f"### {k}", ""]
        mr = r[k]["unsafe_misses_by_reason"]
        if not mr:
            L.append("No unsafe misses.")
        for why, info in mr.items():
            ex = "; ".join(f"{e['manuscript']} {e['candidate']} ({e['expected']} via {'/'.join(e['rules'])}"
                           f"{', consortium only' if e['consortium_only'] else ''})" for e in info["examples"])
            L.append(f"- **{why}**: {info['count']}. Examples: {ex}")
    L += ["", "False alarms by the rules that fired: " + "; ".join(
        f"{k}: " + ", ".join(f"{rules} {n}" for rules, n in r[k]["false_alarms_by_rules_fired"].items())
        for k in ("3y", "5y")) + ".",
          "", "Candidates whose only true link is a consortium paper, by system verdict: " + "; ".join(
        f"{k}: " + ", ".join(f"{vd} {n}" for vd, n in r[k]["consortium_only_candidates"].items()) for k in ("3y", "5y"))
        + ".", "",
          "## 3. Shortlist safety vs keyword-only baseline", "",
          "Problematic = not CLEAR per the oracle, or overloaded.", "",
          "| Policy | Keyword-only top-5 | ReviewGuard shortlist | Same, ignoring consortium-only links |",
          "|---|---|---|---|"]
    for k in ("3y", "5y"):
        v = r[k]
        L.append(f"| {k} | {v['baseline_top5_problematic']} | {v['reviewguard_shortlist_problematic']} | "
                 f"baseline {v['baseline_top5_problematic_excl_consortium']}, ReviewGuard "
                 f"{v['reviewguard_shortlist_problematic_excl_consortium']} |")
    L += ["", "## 4. Expertise retrieval against latent relevance", "",
          "Relevance = cosine between the manuscript's topic mix and each person's true expertise vector "
          "(2 if >= 0.8, 1 if >= 0.5), over people with a paper in the last 10 years.", "",
          "| Method | nDCG@10 | P@10 (grade 2) |", "|---|---|---|"]
    for m, v in r["retrieval"].items():
        L.append(f"| {m} | {v['ndcg@10']:.3f} | {v['p@10']:.3f} |")
    L += ["", "## 5. Runs", "",
          f"Index build: {r['index_build_seconds']} s. Search: {r['search_seconds_per_query']} s per query.", "",
          "| Policy | Seconds per manuscript (mean / median / max) | Run status | Widened (kind: yes/total) |",
          "|---|---|---|---|"]
    for k in ("3y", "5y"):
        v = r[k]
        sp = v["seconds_per_manuscript"]
        wid: dict[str, list[int]] = {}
        for key, n in v["widened_by_kind"].items():
            kind, w = key.split("|")
            wid.setdefault(kind, [0, 0])
            wid[kind][1] += n
            if w == "True":
                wid[kind][0] += n
        L.append(f"| {k} | {sp['mean']} / {sp['median']} / {sp['max']} | "
                 + ", ".join(f"{s} {n}" for s, n in v["run_status"].items()) + " | "
                 + ", ".join(f"{kind} {a}/{b}" for kind, (a, b) in wid.items()) + " |")
    inj = r["3y"]["injection"]
    L += ["", f"Prompt injection detected in {sum(i['detected'] for i in inj)} of {len(inj)} injected abstracts: "
          + "; ".join(f"{i['manuscript']} ({i['position']}): {'yes' if i['detected'] else 'NO'}" for i in inj) + "."]
    L += ["", "## What this shows", "", "WHAT_THIS_SHOWS", ""]
    return "\n".join(L)


def realistic_summary(r: dict) -> dict:
    """The headline numbers of one realistic run, per window (used for before/after comparisons)."""
    out = {}
    for k in ("3y", "5y"):
        v = r[k]
        c = v["categories"]
        out[k] = {"candidates": v["candidates_scored"], "exact": c.get("correct", 0),
                  "unsafe_miss": c.get("unsafe_miss", 0), "safe_imprecise": c.get("safe_imprecise", 0),
                  "downgraded": c.get("downgraded", 0), "false_alarm": c.get("false_alarm", 0),
                  "cautious": c.get("cautious", 0), "shortlist_problematic": v["reviewguard_shortlist_problematic"],
                  "baseline_problematic": v["baseline_top5_problematic"],
                  "injection_detected": f"{sum(i['detected'] for i in v['injection'])}/{len(v['injection'])}",
                  "runs_not_at_gate": sum(n for st, n in v["run_status"].items() if st != "awaiting_approval"),
                  **{f"authors_{a}": n for a, n in v["author_identification"].items()}}
        via = v.get("hits_via_linked_record", {})
        out[k]["via_link"] = sum(via.values())
        out[k]["via_link_on_true_problem"] = sum(via.get(x, 0) for x in ("correct", "safe_imprecise", "downgraded",
                                                                          "upgraded", "imprecise"))
    if "linkage" in r:
        s = r["linkage"]["score"]
        out["linkage"] = {"same_person_links": s["same_person"]["links"],
                          "same_person_precision": s["same_person"]["precision"],
                          "same_person_recall": s["same_person"]["recall"],
                          "possible_links": s["possible"]["links"], "possible_precision": s["possible"]["precision"],
                          "recall_either": s["either"]["recall"], "true_pairs": s["true_pairs"],
                          "wrong_within_name_collisions": s["either"]["wrong_within_name_collisions"],
                          "seconds": r["linkage"]["seconds"]}
    return out


STEP_COLUMNS = [("unsafe_miss", "Unsafe miss"), ("downgraded", "Downgraded"), ("safe_imprecise", "Safe imprecise"),
                ("cautious", "Cautious"), ("false_alarm", "False alarm"), ("exact", "Exact"),
                ("shortlist_problematic", "Shortlist problematic"), ("authors_unresolved_names", "Authors unresolved"),
                ("authors_wrong_person_records", "Wrong-person author records"),
                ("injection_detected", "Injection detected"), ("via_link", "Hits via linked record"),
                ("runs_not_at_gate", "Runs failed")]


def steps_markdown(runs: list[dict]) -> str:
    """Before/after table across labelled runs (reports/realistic_runs/*.json), one block per seed."""
    seeds = sorted({int(s) for r in runs for s in r["seeds"]}, key=lambda x: (x != 42, x))
    L = ["# Realistic evaluation: before / after each change", "",
         "Each row is one labelled run of `python -m scripts.evaluate --dataset realistic --seeds ... --label ...` "
         "over all 60 manuscripts. Seed 42 is the development seed; 7 and 99 are held out (not used for tuning). "
         "Counts are candidates, out of the total vetted.", ""]
    for seed in seeds:
        for w in ("3y", "5y"):
            rows = [r for r in runs if str(seed) in r["seeds"]]
            if not rows:
                continue
            n = rows[0]["seeds"][str(seed)][w]["candidates"]
            L += [f"## Seed {seed}, {w} window ({n} candidates)", "",
                  "| Run | " + " | ".join(c[1] for c in STEP_COLUMNS) + " |", "|---|" + "---|" * len(STEP_COLUMNS)]
            for r in rows:
                s = r["seeds"][str(seed)][w]
                L.append(f"| {r['label']} | " + " | ".join(str(s.get(c[0], "")) for c in STEP_COLUMNS) + " |")
            L.append("")
        linked = [r for r in runs if str(seed) in r["seeds"] and "linkage" in r["seeds"][str(seed)]]
        if linked:
            lk = linked[0]["seeds"][str(seed)]["linkage"]
            L += [f"Record linkage, seed {seed}: {lk['true_pairs']} true pairs of records of one person. "
                  f"'Same person': {lk['same_person_links']} links, precision {lk['same_person_precision']}, "
                  f"recall {lk['same_person_recall']}. 'Possible': {lk['possible_links']} links, precision "
                  f"{lk['possible_precision']}. Recall of either: {lk['recall_either']}. Wrong links between people "
                  f"who share a name: {lk['wrong_within_name_collisions']}. Built in {lk['seconds']} s.", ""]
    return "\n".join(L)


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["realistic", "planted"], default="realistic",
                    help="realistic: the app's dataset (default); planted: the test fixture with planted cases")
    ap.add_argument("--seeds", default=str(REALISTIC_SEED), help="realistic: comma-separated seeds, e.g. 42,7,99")
    ap.add_argument("--parallel", type=int, default=1, help="realistic: manuscripts run at the same time")
    ap.add_argument("--label", help="realistic: save a summary as reports/realistic_runs/<label>.json and update "
                                    "reports/evaluation_realistic_steps.md (the full report is not rewritten)")
    ap.add_argument("--compare", help="realistic: label of an earlier run to print a before/after table against")
    ap.add_argument("--link-records", action="store_true",
                    help="realistic: run the record-linkage job (data/link_records) before the runs")
    ap.add_argument("--policy", action="append", default=[], metavar="KEY=VALUE",
                    help="realistic: policy override for every run, e.g. identify_authors_by_name_form=true")
    args = ap.parse_args()
    if args.dataset == "realistic":
        return main_realistic(args)
    tmp = Path(tempfile.mkdtemp(prefix="rg-eval-"))
    template = tmp / "template.db"
    build(template)
    gt = json.loads((ROOT / "tests" / "fixtures" / "ground_truth.json").read_text())
    t0 = time.time()
    results = {"conflicts": eval_conflicts(gt, tmp, template), "retrieval": eval_retrieval(tmp, template),
               "parallel": eval_parallel(tmp, template), "faults": eval_faults(gt, tmp, template),
               "reconciliation": eval_reconciliation(gt, tmp, template)}
    results["eval_seconds"] = round(time.time() - t0, 1)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    (out / "evaluation.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8", newline="\n")
    (out / "evaluation.md").write_text(to_markdown(results), encoding="utf-8", newline="\n")
    print(to_markdown(results))


def parse_policy(items: list[str]) -> dict:
    """["key=true", "k2=3"] -> {"key": True, "k2": 3}; values are read as JSON when possible."""
    out = {}
    for item in items:
        k, _, v = item.partition("=")
        try:
            out[k.strip()] = json.loads(v)
        except json.JSONDecodeError:
            out[k.strip()] = v
    return out


def main_realistic(args) -> None:
    seeds = [int(x) for x in str(args.seeds).split(",") if x.strip()]
    if args.label:
        runs_dir = ROOT / "reports" / "realistic_runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        path = runs_dir / f"{args.label}.json"
        saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else             {"label": args.label, "created": time.time(), "parallel": args.parallel, "seeds": {}}  # re-runs merge seeds
        saved["policy"] = parse_policy(args.policy)
        saved["link_records"] = bool(args.link_records)
        for seed in seeds:
            t0 = time.time()
            r = eval_realistic(Path(tempfile.mkdtemp(prefix=f"rg-eval-real-{seed}-")), seed=seed,
                               parallel=args.parallel, policy=parse_policy(args.policy), link=args.link_records)
            saved["seeds"][str(seed)] = {**realistic_summary(r), "eval_seconds": round(time.time() - t0, 1)}
            print(f"seed {seed}: {json.dumps(saved['seeds'][str(seed)])}", flush=True)
            path.write_text(json.dumps(saved, indent=2), encoding="utf-8", newline="\n")  # saved after each seed
        runs = sorted((json.loads(f.read_text(encoding="utf-8")) for f in runs_dir.glob("*.json")),
                      key=lambda r: r["created"])
        md = steps_markdown(runs)
        (ROOT / "reports" / "evaluation_realistic_steps.md").write_text(md, encoding="utf-8", newline="\n")
        if args.compare:
            md = steps_markdown([r for r in runs if r["label"] in (args.compare, args.label)])
        print(md)
        return
    if seeds != [REALISTIC_SEED] or args.parallel != 1:
        raise SystemExit("the full report is for seed 42, run sequentially; use --label for other seeds or --parallel")
    tmp = Path(tempfile.mkdtemp(prefix="rg-eval-real-"))
    t0 = time.time()
    results = eval_realistic(tmp)
    results["eval_seconds"] = round(time.time() - t0, 1)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    (out / "evaluation_realistic.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8",
                                                   newline="\n")
    md = realistic_markdown(results)
    notes = ROOT / "reports" / "evaluation_realistic_notes.md"  # hand-written interpretation, kept across runs
    md = md.replace("WHAT_THIS_SHOWS", notes.read_text(encoding="utf-8").strip() if notes.exists()
                    else "_Write the interpretation in reports/evaluation_realistic_notes.md._")
    (out / "evaluation_realistic.md").write_text(md, encoding="utf-8", newline="\n")
    print(md)


if __name__ == "__main__":
    main()
