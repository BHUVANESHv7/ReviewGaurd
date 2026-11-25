"""Simulate reviewers answering the declaration questions, and measure what Declaration Reconciliation 2.0 does.

    python -m eval.simulate_declarations --seed 42            (one seed)
    python -m eval.simulate_declarations --seeds 42,7,99      (writes reports/declarations_simulation.md / .json)

For each seed the realistic world is generated afresh (data/realistic.py). The latent TRUE world is the ground truth
(the same one the independent oracle uses, via data/oracle.py's World): true co-authorships with their true years,
true careers, true advisor relations. The comparison engine only sees the noisy database, through the same
authors-mcp tools as the app (app/declaration_checks.py).

Per manuscript, reviewers are drawn from the people relevant to it (not its authors) and given one of four kinds:
    honest          declares every true link (co-authorship in the window, a shared institution, an advisor)
    forgetful       declares each true link with probability 0.5
    concealing      answers No to everything
    wrong identity  answers honestly about themselves, but their account points to the record of a different
                    person with the same name (the common-name collisions of the dataset)

Reported (per seed, per kind):
    caught          undeclared true links (a No where the truth is Yes) that come out as DISCREPANCY or
                    REQUIRES_REVIEW, i.e. reach the editor as a difference
    unseen surfaced true advisor relations (invisible to the rules) declared with a Yes -> REQUIRES_REVIEW
    false discrepancy  honest No answers (truth No) that come out as DISCREPANCY: data noise blamed on the reviewer
    workload        cases opened per manuscript
Deterministic for a seed. Nothing is tuned to these numbers.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import sys
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["RG_ENV_FILE"] = str(ROOT / "tests" / "no-such.env")  # offline and deterministic: no .env, no LLM
for _k in ("GEMINI_API_KEY", "OPENAI_API_KEY"):
    os.environ.pop(_k, None)

KINDS = ("honest", "forgetful", "concealing", "wrong_identity")
CHECKABLE = ("coauthorship", "institution")
PER_MANUSCRIPT = 6   # honest / forgetful / concealing reviewers drawn per manuscript (2 of each)


def _overlap(a: list, b: list, now: int) -> bool:
    for i1, s1, e1 in a:
        for i2, s2, e2 in b:
            if i1 == i2 and max(s1, s2) <= min(e1 or now, e2 or now):
                return True
    return False


async def simulate(seed: int, authors: int = 5000) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix=f"rg-decl-sim-{seed}-"))
    db, gtp = tmp / "sim.db", tmp / "gt.json"
    os.environ.update(RG_DB_PATH=str(db), RG_OUTBOX_DIR=str(tmp / "outbox"), RG_TOOL_TIMEOUT="30")
    from app.config import Settings
    from app.conflict.declarations import DISCREPANCY, REQUIRES_REVIEW, compare, opens_case
    from app.db import Store
    from app.declaration_checks import evidence_from, manuscript_side, reviewer_side
    from app.declaration_service import questions_for
    from app.graph.workflow import load_manuscript_row
    from app.mcp_client import Toolbox
    from app.observability import Tracer
    from app.schemas import Policy
    from data import oracle, realistic
    from data.link_records import run as link_records

    t0 = time.time()
    g = realistic.Generator(seed, authors)
    gt = g.build(db, gtp)
    link_records(db)
    world = oracle.World({"persons": {p.pid: {"name": p.name, "career": p.career, "email": p.email}
                                      for p in g.persons.values()},
                          "institutions": {i: {"domain": d["domain"]} for i, d in g.insts.items()},
                          "papers": {w: {"year": v["year"], "authors": v["authors"], "consortium": v["consortium"]}
                                     for w, v in g.papers.items()}})
    advisor = {p.pid: p.advisor for p in g.persons.values() if p.advisor}
    records_of: dict[str, list[str]] = defaultdict(list)
    for rid, pid in sorted(gt["record_person"].items()):
        records_of[pid].append(rid)
    twins: dict[str, list[str]] = {}
    for n in gt["noise"]:
        if n["type"] == "name_collision":
            for pid in n["persons"]:
                twins[pid] = [q for q in n["persons"] if q != pid]
    p = Policy()
    questions = questions_for(p)
    year = gt["submitted_year"]
    rng = random.Random(f"declarations-{seed}")
    store = Store(db)
    tally: dict[str, Counter] = {k: Counter() for k in KINDS}
    cases_total, n_ms = 0, 0

    def truth(pid: str, ms_authors: list[str]) -> dict[str, bool]:
        co = world.co(pid, year - p.coauthor_window_years, year)
        return {"coauthorship": any(a in co for a in ms_authors),
                "institution": any(_overlap(world.persons[pid]["career"], world.persons[a]["career"], year)
                                   for a in ms_authors),
                "personal": any(advisor.get(pid) == a or advisor.get(a) == pid for a in ms_authors),
                "financial": False, "professional": False}

    async with Toolbox(Tracer(store, "declaration-sim"), Settings()) as tb:
        for mid in sorted(gt["manuscripts"]):
            m = gt["manuscripts"][mid]
            ms_authors = m["authors"]
            manuscript = load_manuscript_row(store, mid)
            ms_side = await manuscript_side(tb, store, Settings(), p, manuscript, None)
            pool = sorted(q for q, grade in m["relevance"].items() if grade >= 1 and q not in ms_authors)
            # reviewers with a true link are over-represented on purpose, so every kind meets some
            linked = [q for q in pool if any(truth(q, ms_authors)[k] for k in ("coauthorship", "institution", "personal"))]
            picked = rng.sample(linked, min(3, len(linked)))
            picked += rng.sample([q for q in pool if q not in picked], min(PER_MANUSCRIPT - len(picked), len(pool)))
            kinds = [KINDS[i % 3] for i in range(len(picked))]
            wrong = [q for q in pool if q in twins]
            if wrong:
                picked.append(rng.choice(wrong))
                kinds.append("wrong_identity")
            n_ms += 1
            for pid, kind in zip(picked, kinds):
                tr = truth(pid, ms_authors)
                answers = {}
                for q in questions:
                    t = tr.get(q["id"], False)
                    yes = t and (kind in ("honest", "wrong_identity") or (kind == "forgetful" and rng.random() < 0.5))
                    answers[q["id"]] = {"answer": "yes" if yes else "no", "details": "declared" if yes else ""}
                if kind == "wrong_identity":
                    other = rng.choice(twins[pid])
                    record = records_of[other][0]
                else:
                    record = records_of[pid][0]
                ev = evidence_from(record, year, ms_side, await reviewer_side(tb, record))
                items = compare(questions, answers, "", ev, p)
                by = {it["question_id"]: it for it in items}
                c = tally[kind]
                c["reviewers"] += 1
                if opens_case(items, questions, p.declarations.case_on_unverified):
                    c["cases"] += 1
                    cases_total += 1
                for qid in CHECKABLE:
                    st = by[qid]["status"]
                    said, t = answers[qid]["answer"], tr[qid]
                    c[f"{qid}:{'true' if t else 'false'}:{said}:{st}"] += 1
                    if t and said == "no":
                        c["undeclared"] += 1
                        c["undeclared_caught"] += st in (DISCREPANCY, REQUIRES_REVIEW)
                        c["undeclared_unverified"] += st == "UNVERIFIED"
                    if not t and said == "no":
                        c["honest_no"] += 1
                        c["false_discrepancy"] += st == DISCREPANCY
                if tr["personal"]:
                    c["true_unseen"] += 1
                    c["unseen_surfaced"] += answers["personal"]["answer"] == "yes" and \
                        by["personal"]["status"] == REQUIRES_REVIEW
    store.close()
    rate = lambda a, b: round(a / b, 3) if b else None  # noqa: E731
    per_kind = {}
    for k, c in tally.items():
        per_kind[k] = {"reviewers": c["reviewers"], "cases": c["cases"],
                       "undeclared_true_links": c["undeclared"], "caught": c["undeclared_caught"],
                       "caught_rate": rate(c["undeclared_caught"], c["undeclared"]),
                       "undeclared_unverified": c["undeclared_unverified"],
                       "no_answers_where_truth_is_no": c["honest_no"], "false_discrepancies": c["false_discrepancy"],
                       "false_discrepancy_rate": rate(c["false_discrepancy"], c["honest_no"]),
                       "true_unseen_relations": c["true_unseen"], "unseen_surfaced": c["unseen_surfaced"]}
    und = sum(tally[k]["undeclared"] for k in ("forgetful", "concealing"))
    caught = sum(tally[k]["undeclared_caught"] for k in ("forgetful", "concealing"))
    hn = sum(tally[k]["honest_no"] for k in ("honest", "forgetful", "concealing"))
    fd = sum(tally[k]["false_discrepancy"] for k in ("honest", "forgetful", "concealing"))
    return {"seed": seed, "manuscripts": n_ms, "seconds": round(time.time() - t0, 1),
            "summary": {"undeclared_true_links": und, "caught": caught, "caught_rate": rate(caught, und),
                        "unseen_relations": sum(tally[k]["true_unseen"] for k in KINDS),
                        "unseen_surfaced": sum(tally[k]["unseen_surfaced"] for k in KINDS),
                        "no_answers_where_truth_is_no": hn, "false_discrepancies": fd,
                        "false_discrepancy_rate": rate(fd, hn),
                        "wrong_identity_cases": f"{tally['wrong_identity']['cases']}/{tally['wrong_identity']['reviewers']}",
                        "cases_per_manuscript": round(cases_total / n_ms, 2) if n_ms else None,
                        "reviewers": sum(tally[k]["reviewers"] for k in KINDS)},
            "per_kind": per_kind}


def markdown(results: list[dict]) -> str:
    L = ["# Declaration Reconciliation 2.0: simulated reviewers", "",
         "`python -m eval.simulate_declarations --seeds 42,7,99`. Truth: the generator's latent world (true "
         "co-authorships, careers, advisors). The comparison sees only the noisy database, through authors-mcp. "
         "Run once per seed; nothing tuned to these numbers.", "",
         "| Seed | Reviewers | Undeclared true links caught | Unseen relations surfaced | False discrepancies (data noise) | Wrong-identity cases | Cases per manuscript |",
         "|---|---|---|---|---|---|---|"]
    for r in results:
        s = r["summary"]
        L.append(f"| {r['seed']} | {s['reviewers']} | {s['caught']}/{s['undeclared_true_links']} "
                 f"({s['caught_rate']}) | {s['unseen_surfaced']}/{s['unseen_relations']} | "
                 f"{s['false_discrepancies']}/{s['no_answers_where_truth_is_no']} ({s['false_discrepancy_rate']}) | "
                 f"{s['wrong_identity_cases']} | {s['cases_per_manuscript']} |")
    L += ["", "Per kind of reviewer (all seeds):", "",
          "| Kind | Reviewers | Cases | Undeclared true links | Caught | Of those, UNVERIFIED | False discrepancies |",
          "|---|---|---|---|---|---|---|"]
    for k in KINDS:
        tot = Counter()
        for r in results:
            for f, v in r["per_kind"][k].items():
                if isinstance(v, int):
                    tot[f] += v
        L.append(f"| {k.replace('_', ' ')} | {tot['reviewers']} | {tot['cases']} | {tot['undeclared_true_links']} | "
                 f"{tot['caught']} | {tot['undeclared_unverified']} | {tot['false_discrepancies']}/"
                 f"{tot['no_answers_where_truth_is_no']} |")
    L += ["", "Definitions: *caught* = a No to a checkable question whose true answer is Yes comes out as DISCREPANCY "
          "or REQUIRES_REVIEW. *Unseen relations* = true advisor/student relations (no rule can see them); "
          "*surfaced* = declared with a Yes and routed to the editor as REQUIRES_REVIEW. *False discrepancy* = a "
          "truthful No that comes out as DISCREPANCY because of data noise (wrong year, split or merged records, "
          "name collisions). Wrong-identity reviewers answer about themselves while their account points to a "
          "namesake's record; a case means the mismatch reached the editor.", ""]
    return "\n".join(L)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int)
    ap.add_argument("--seeds", default="42,7,99")
    ap.add_argument("--authors", type=int, default=5000)
    args = ap.parse_args(argv)
    seeds = [args.seed] if args.seed is not None else [int(x) for x in args.seeds.split(",")]
    results = []
    for seed in seeds:
        r = asyncio.run(simulate(seed, args.authors))
        print(json.dumps({"seed": seed, **r["summary"], "seconds": r["seconds"]}), flush=True)
        results.append(r)
    out = ROOT / "reports"
    if args.seed is None:
        (out / "declarations_simulation.json").write_text(json.dumps(results, indent=2), encoding="utf-8", newline="\n")
        (out / "declarations_simulation.md").write_text(markdown(results), encoding="utf-8", newline="\n")
    print(markdown(results))


if __name__ == "__main__":
    main()
