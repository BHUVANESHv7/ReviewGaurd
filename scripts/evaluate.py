"""Evaluation: does it work, and is it better than keyword-only matching?

1. Conflict detection vs planted ground truth (all manuscripts, 3- and 5-year policy).
2. Shortlist safety vs a keyword-only baseline (top-5 by expertise, no screening).
3. Retrieval quality: TF-IDF vs BM25 vs hybrid RRF (nDCG@10, P@10).
4. Parallel vs sequential vetting time (simulated 50 ms tool latency).
5. Fault tolerance: 30% transient tool errors.
6. Declaration reconciliation: planted reviewer replies vs ground truth, end to end, a paper published
   after the run, re-check lookups failing, and the coverage it yields.

Writes reports/evaluation.md and reports/evaluation.json.
    python -m scripts.evaluate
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

from data.generate_sample import build  # noqa: E402

VERDICTS = ["CLEAR", "FLAG", "UNVERIFIED", "CONFLICT"]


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
    rid = jm.create_run(ms_id, overrides or {})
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
            rid = jm.create_run(ms_id, {"coauthor_window_years": years})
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
         "Synthetic dataset with planted conflicts (`data/generate_sample.py`, seed 42). Offline LLM fallback. "
         "Numbers come from `python -m scripts.evaluate`.", ""]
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


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="rg-eval-"))
    template = tmp / "template.db"
    build(template)
    gt = json.loads((ROOT / "data" / "ground_truth.json").read_text())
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


if __name__ == "__main__":
    main()
