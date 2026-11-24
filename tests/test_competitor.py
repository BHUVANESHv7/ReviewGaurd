"""Possible-competitor badge (policy competitor_check): a badge like "Overloaded", or rule R9 -> FLAG when the
policy says so. Never changes R1-R8."""
import asyncio
import json
import sqlite3

from app.config import get_settings
from app.conflict.rules import COMPETITOR_TEXT, AuthorContext, CandidateData, ManuscriptContext, evaluate
from app.db import init_db
from app.schemas import (
    Affiliation, AuthorRecord, CompetitorCheck, Policy, ReviewerLoad, SimilarPaper, Verdict,
)
from mcp_servers.authors_mcp.expertise import ExpertiseIndex, recent_similar_papers
from tests.test_workflow import run_to_gate

AS_VERDICT = Policy(competitor_check=CompetitorCheck(as_verdict=True))
OFF = Policy(competitor_check=CompetitorCheck(enabled=False))


def ms():
    return ManuscriptContext(submitted_year=2026, authors=[AuthorContext(author_id="M1", name="Author", affiliations=[],
                                                                         coauthor_ids=set())])


def cand(papers):
    return CandidateData(candidate_id="C1", name="Cand", record=AuthorRecord(author_id="C1", name="Cand", orcid="0"),
                         coauthor_links=[], affiliations=[Affiliation(institution_id="I9", ror_id=None, name="Inst", email_domain=None,
                                                             start_year=2015, end_year=None)],
                         load=ReviewerLoad(author_id="C1", active_reviews=0,
                                                                                 completed_last_year=0, known=True),
                         sources=["search"], competitor_papers=papers)


def paper(i, sim=0.8, year=2025):
    return SimilarPaper(work_id=f"W{i}", title=f"Paper {i}", year=year, doi=f"10.1/{i}", similarity=sim)


# ------------------------------------------------------------------ the rule --
def test_two_recent_close_papers_give_the_badge_but_not_a_verdict():
    base = evaluate(cand([]), ms(), Policy())
    r = evaluate(cand([paper(1), paper(2, 0.65)]), ms(), Policy())
    assert r.competitor is True and len(r.competitor_papers) == 2
    assert r.competitor_papers[0].doi == "10.1/1" and r.competitor_papers[0].similarity == 0.8
    assert r.verdict == base.verdict  # badge only: still ranked
    assert not any(h.rule_id == "R9" for h in r.hits) and "R9" not in [c.rule_id for c in r.checks]


def test_one_paper_is_not_enough():
    r = evaluate(cand([paper(1)]), ms(), Policy())
    assert r.competitor is False and r.competitor_papers == []


def test_disabled_shows_nothing():
    r = evaluate(cand([paper(1), paper(2)]), ms(), OFF)
    assert r.competitor is None and r.competitor_papers == []


def test_as_verdict_raises_a_flag_with_evidence_and_an_r9_check():
    r = evaluate(cand([paper(1), paper(2)]), ms(), AS_VERDICT)
    assert r.verdict == Verdict.FLAG
    h = next(h for h in r.hits if h.rule_id == "R9")
    assert h.verdict == Verdict.FLAG and h.message == COMPETITOR_TEXT and len(h.evidence) == 2
    assert next(c for c in r.checks if c.rule_id == "R9").status == "hit"
    assert next(c for c in evaluate(cand([paper(1)]), ms(), AS_VERDICT).checks if c.rule_id == "R9").status == "pass"


def test_as_verdict_with_a_failed_lookup_is_unverified_not_a_silent_pass():
    c = cand(None)
    c.fetch_errors["competitor"] = "TRANSIENT: timeout"
    r = evaluate(c, ms(), AS_VERDICT)
    assert r.verdict == Verdict.UNVERIFIED and r.competitor is None
    assert next(x for x in r.checks if x.rule_id == "R9").status == "skipped"


def test_neutral_wording():
    assert COMPETITOR_TEXT == "Recent work closely overlaps this manuscript: possible competitor. Editor to judge."


# --------------------------------------------------------- the search scores --
def test_recent_similar_papers_respects_window_and_threshold(tmp_path):
    path = tmp_path / "s.db"
    init_db(path)
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    text = "graph attention networks for molecular property prediction with message passing"
    c.executemany("INSERT INTO authors VALUES (?,?,?,?,?,?)", [("A1", "A One", "a one", None, None, "x"),
                                                               ("A2", "B Two", "b two", None, None, "x")])
    rows = [("W1", text, 2025, "A1"), ("W2", text + " revisited", 2024, "A1"),   # recent, near-identical
            ("W3", text, 2020, "A1"),                                            # old: outside a 2-year window
            ("W4", "soil moisture remote sensing in arid regions", 2025, "A1"),  # recent, unrelated
            ("W5", "protein folding with diffusion", 2025, "A2")]
    for wid, title, year, aid in rows:
        c.execute("INSERT INTO works VALUES (?,?,?,?,?,?)", (wid, title, "", year, f"10.1/{wid}", "x"))
        c.execute("INSERT INTO authorships VALUES (?,?,?)", (wid, aid, 0))
    c.commit()
    idx = ExpertiseIndex(c)
    found = recent_similar_papers(idx, text, ["A1", "A2", "A9"], since_year=2024, min_similarity=0.6)
    assert [p["work_id"] for p in found["A1"]] == ["W1", "W2"]
    assert found["A2"] == [] and found["A9"] == []
    assert all(p["similarity"] >= 0.6 for p in found["A1"])
    wide = recent_similar_papers(idx, text, ["A1"], since_year=2019, min_similarity=0.6)
    assert {p["work_id"] for p in wide["A1"]} == {"W1", "W2", "W3"}


# ---------------------------------------------------------------- end to end --
def _make_competitor(ground_truth, ms_id="MS-001", case="S_ok"):
    """Give a planted clear candidate two 2025 papers that restate the manuscript."""
    cid = next(c for c, lab in ground_truth[ms_id]["labels"].items() if lab["case"] == case)
    c = sqlite3.connect(str(get_settings().db_path))
    title, abstract = c.execute("SELECT title, abstract FROM manuscripts WHERE id=?", (ms_id,)).fetchone()
    for i in (1, 2):
        c.execute("INSERT INTO works VALUES (?,?,?,?,?,?)", (f"WCOMP{i}", title, abstract, 2025, f"10.9/comp{i}", "x"))
        c.execute("INSERT INTO authorships VALUES (?,?,?)", (f"WCOMP{i}", cid, 0))
    c.commit()
    c.close()
    return cid


def test_run_badges_the_competitor_keeps_the_verdict_and_audits(env, ground_truth):
    cid = _make_competitor(ground_truth)
    store, _, rid, v = run_to_gate(env, "MS-001")
    r = v["reports"][cid]
    assert r["competitor"] is True and r["verdict"] == "CLEAR"
    assert {e["doi"] for e in r["competitor_papers"]} == {"10.9/comp1", "10.9/comp2"}
    rows = store.query("SELECT details FROM audit_log WHERE action='competitor_badge'")
    assert any(json.loads(x["details"])["candidate"] == cid and json.loads(x["details"])["run_id"] == rid
               for x in rows)
    others = [c for c, rep in v["reports"].items() if c != cid and rep.get("competitor")]
    assert not others


def test_run_with_as_verdict_flags_the_competitor(env, ground_truth):
    cid = _make_competitor(ground_truth)
    _, _, _, v = run_to_gate(env, "MS-001", {"competitor_check": {"as_verdict": True}})
    r = v["reports"][cid]
    assert r["verdict"] == "FLAG" and any(h["rule_id"] == "R9" for h in r["hits"])
    assert cid not in [s["author_id"] for s in v["shortlist"]]  # a FLAG is not ranked; the editor may override


def test_run_with_the_check_disabled(env, ground_truth):
    cid = _make_competitor(ground_truth)
    _, _, _, v = run_to_gate(env, "MS-001", {"competitor_check": {"enabled": False}})
    assert v["reports"][cid]["competitor"] is None
    assert not any(r.get("competitor") for r in v["reports"].values())


def test_nested_policy_override_keeps_the_other_settings(tmp_path):
    from app.conflict.policy import load_policy
    path = tmp_path / "p.yaml"
    path.write_text("competitor_check:\n  window_years: 4\n  min_papers: 3\n")
    p = load_policy(path, {"competitor_check": {"as_verdict": True}})
    assert (p.competitor_check.window_years, p.competitor_check.min_papers, p.competitor_check.as_verdict) == (4, 3, True)
