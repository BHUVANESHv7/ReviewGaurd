"""Evaluation: does it work, and is it better than keyword-only matching?

1. Conflict detection vs planted ground truth (all manuscripts, 3- and 5-year policy).
2. Shortlist safety vs a keyword-only baseline (top-5 by expertise, no screening).
3. Retrieval quality: TF-IDF vs BM25 vs hybrid RRF (nDCG@10, P@10).
4. Parallel vs sequential vetting time (simulated 50 ms tool latency).
5. Fault tolerance: 30% transient tool errors.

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
          "## Limitations", "",
          "- Ground truth is synthetic: it proves the rules and plumbing behave as specified, not that real-world "
          "author data is clean. Real data adds name-disambiguation and affiliation errors.",
          "- Retrieval relevance is defined from paper titles, which favours lexical methods.",
          "- Conflicts that are not in publication data (advisor, friendship, competing grants) are not detected.", ""]
    return "\n".join(L)


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="rg-eval-"))
    template = tmp / "template.db"
    build(template)
    gt = json.loads((ROOT / "data" / "ground_truth.json").read_text())
    t0 = time.time()
    results = {"conflicts": eval_conflicts(gt, tmp, template), "retrieval": eval_retrieval(tmp, template),
               "parallel": eval_parallel(tmp, template), "faults": eval_faults(gt, tmp, template)}
    results["eval_seconds"] = round(time.time() - t0, 1)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    (out / "evaluation.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8", newline="\n")
    (out / "evaluation.md").write_text(to_markdown(results), encoding="utf-8", newline="\n")
    print(to_markdown(results))


if __name__ == "__main__":
    main()
