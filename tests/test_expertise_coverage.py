"""Research expertise coverage: components, per-component scores with evidence, the complementary panel, and its
integration with the conflict verdicts, the workflow and the API."""
import sqlite3

import pytest
import requests

from app.agents.topic_extractor import components_for, heuristic_components, heuristic_topics
from app.config import get_settings
from app.expertise import coverage, panel
from app.schemas import (
    AuthorComponentScores, ComponentEvidence, ComponentScore, ComponentScoresResult, ConflictReport, Policy,
    ResearchComponent, Verdict,
)
from tests.test_api import server, wait  # noqa: F401  (fixture)
from tests.test_workflow import run_to_gate

P = Policy()
COMPS = [ResearchComponent(name="medical image processing", kind="application"),
         ResearchComponent(name="deep learning", kind="method"),
         ResearchComponent(name="cnn architecture", kind="method"),
         ResearchComponent(name="performance evaluation", kind="evaluation"),
         ResearchComponent(name="medical diagnosis", kind="application")]
NAMES = [c.name for c in COMPS]


def report(cid, verdict="CLEAR", active=0, overloaded=False, expertise=0.5):
    return ConflictReport(candidate_id=cid, candidate_name=f"Reviewer {cid}", verdict=Verdict(verdict),
                          active_reviews=active, overloaded=overloaded, expertise=expertise)


def scores(table: dict[str, list[int]]) -> ComponentScoresResult:
    """table: author -> one score per component in COMPS order (each non-zero score gets one evidence paper)."""
    return ComponentScoresResult(
        components=NAMES, reference={c: 0.4 for c in NAMES}, supporting_papers={c: 10 for c in NAMES},
        authors=[AuthorComponentScores(author_id=a, scores=[
            ComponentScore(component=c, score=s, evidence=[ComponentEvidence(
                work_id=f"W-{a}-{i}", title=f"{c} paper by {a}", year=2024, similarity=s / 200)] if s else [])
            for i, (c, s) in enumerate(zip(NAMES, row))]) for a, row in table.items()])


def matrix(table, reports, comps=COMPS):
    return coverage.build(comps, scores(table), {r.candidate_id: r for r in reports},
                          {r.candidate_id: r.candidate_name for r in reports}, P)


# The scenario from the spec: four reviewers, each strong in different components.
SPEC = {"A": [90, 20, 10, 15, 50], "B": [45, 95, 90, 45, 10], "C": [10, 15, 55, 92, 10], "D": [55, 10, 10, 20, 94]}


# ------------------------------------------------------------------- scenarios --
def test_all_components_covered_by_complementary_reviewers():
    cov = matrix(SPEC, [report(x) for x in "ABCD"])
    res = panel.select(cov, P, size=4)
    assert {m["author_id"] for m in res["members"]} == set("ABCD")
    assert res["covered"] == 5 and res["uncovered"] == []
    assert cov["matrix"]["B"]["deep learning"]["level"] == "High"
    assert cov["matrix"]["B"]["medical image processing"]["level"] == "Medium"
    assert cov["matrix"]["A"]["deep learning"]["level"] == "Low"
    b = next(m for m in res["members"] if m["author_id"] == "B")
    assert "deep learning (High, 95)" in b["reason"] and "cnn architecture (High, 90)" in b["reason"]
    assert b["evidence"]["deep learning"][0]["title"] == "deep learning paper by B"


def test_some_components_not_covered():
    table = {"A": [90, 20, 10, 15, 10], "B": [10, 95, 90, 10, 10]}
    res = panel.select(matrix(table, [report("A"), report("B")]), P, size=2)
    assert res["covered"] == 3
    assert {u["component"] for u in res["uncovered"]} == {"performance evaluation", "medical diagnosis"}
    u = next(u for u in res["uncovered"] if u["component"] == "medical diagnosis")
    assert u["best_panel_score"] == 10 and u["best_eligible"]["score"] == 10


def test_near_identical_reviewers_are_not_doubled_up():
    table = {"B": [10, 95, 90, 10, 10], "B2": [10, 94, 91, 10, 10], "D": [20, 10, 10, 20, 80]}
    res = panel.select(matrix(table, [report(x, expertise=e) for x, e in (("B", .9), ("B2", .95), ("D", .1))]),
                       P, size=2)
    ids = [m["author_id"] for m in res["members"]]
    assert "D" in ids and not {"B", "B2"} <= set(ids)  # the second B adds nothing D does not


def test_high_expertise_with_conflict_is_never_selected_or_addable():
    table = {"X": [99, 99, 99, 99, 99], "A": [80, 50, 50, 50, 10]}
    cov = matrix(table, [report("X", "CONFLICT", expertise=1.0), report("A")])
    res = panel.select(cov, P, size=2)
    assert [m["author_id"] for m in res["members"]] == ["A"]
    assert any("excluded by the conflict rules" in n and "Reviewer X" in n for n in res["notes"])
    assert next(u for u in res["uncovered"] if u["component"] == "medical diagnosis")["best_any"]["verdict"] == "CONFLICT"
    with pytest.raises(panel.PanelError, match="CONFLICT"):
        panel.select(cov, P, include=["X"])
    assert next(r for r in cov["reviewers"] if r["author_id"] == "X")["eligibility"] == coverage.EXCLUDED


@pytest.mark.parametrize("verdict", ["UNVERIFIED", "FLAG"])
def test_flag_or_unverified_only_when_the_editor_adds_them(verdict):
    table = {"U": [95, 95, 95, 95, 95], "A": [60, 60, 20, 20, 20]}
    cov = matrix(table, [report("U", verdict), report("A")])
    auto = panel.select(cov, P, size=2)
    assert [m["author_id"] for m in auto["members"]] == ["A"]  # not treated as eligible automatically
    manual = panel.select(cov, P, size=2, include=["U"])
    u = next(m for m in manual["members"] if m["author_id"] == "U")
    assert u["manual"] and "approval needs a written override" in u["reason"]


def test_workload_breaks_ties_and_overloaded_reviewers_are_not_picked():
    table = {"Busy": [90, 90, 10, 10, 10], "Free": [90, 90, 10, 10, 10], "Full": [99, 99, 99, 99, 99]}
    reps = [report("Busy", active=2), report("Free", active=0), report("Full", active=3, overloaded=True)]
    res = panel.select(matrix(table, reps), P, size=1)
    assert [m["author_id"] for m in res["members"]] == ["Free"]
    assert "0 active review(s), limit 3" in res["members"][0]["reason"]
    with_full = panel.select(matrix(table, reps), P, size=1, include=["Full"])
    assert with_full["members"][0]["author_id"] == "Full" and "review limit" in with_full["members"][0]["reason"]


def test_insufficient_eligible_reviewers():
    table = {"A": [80, 10, 10, 10, 10], "F": [10, 80, 10, 10, 10], "X": [10, 10, 80, 10, 10]}
    res = panel.select(matrix(table, [report("A"), report("F", "FLAG"), report("X", "CONFLICT")]), P, size=3)
    assert len(res["members"]) == 1
    assert any(n.startswith("Only 1 of 3 reviewers could be chosen") for n in res["notes"])


def test_editor_changes_the_panel():
    cov = matrix(SPEC, [report(x) for x in "ABCD"])
    auto = [m["author_id"] for m in panel.select(cov, P, size=3)["members"]]
    removed = auto[0]
    res = panel.select(cov, P, size=3, exclude=[removed])
    assert removed not in [m["author_id"] for m in res["members"]] and len(res["members"]) == 3
    small = panel.select(cov, P, size=2)
    assert len(small["members"]) == 2
    with pytest.raises(panel.PanelError, match="both added and removed"):
        panel.select(cov, P, include=["A"], exclude=["A"])
    with pytest.raises(panel.PanelError, match="not a candidate"):
        panel.select(cov, P, include=["nobody"])


def test_levels_follow_policy_thresholds():
    strict = Policy(expertise_high=95, expertise_medium=80)
    assert coverage.level(90, P) == "High" and coverage.level(90, strict) == "Medium"
    assert coverage.level(50, strict) == "Low"
    with pytest.raises(ValueError):
        Policy(expertise_high=40, expertise_medium=40)


# ------------------------------------------------------------- components --
def test_heuristic_components_use_keywords_and_skip_generic_phrases():
    comps = heuristic_components(
        "Benchmarking RAG on drought monitoring",
        "We study drought monitoring. We analyse when RAG fails and why. We also study open-domain question "
        "answering as a secondary setting. Experiments cover 9 settings and several strong baselines.",
        ["retrieval-augmented generation", "drought monitoring"])
    names = [c.name for c in comps]
    assert names[:2] == ["retrieval-augmented generation", "drought monitoring"]
    assert comps[0].kind == "method" and comps[1].kind == "application"
    assert "open-domain question answering" in names
    assert not any(w in n for n in names for w in ("strong baselines", "analyse when", "secondary setting"))


def test_llm_components_are_used_when_given():
    t = heuristic_topics("A title here", "Some abstract text about graphs.", ["graph learning", "chemistry"])
    t.components = [ResearchComponent(name="message passing", kind="method")]
    assert [c.name for c in components_for({"title": "x", "abstract": "y", "keywords": []}, t)] == ["message passing"]


# ------------------------------------------------- scores from real papers --
def test_component_scores_rest_on_the_authors_own_papers(env):
    from mcp_servers.authors_mcp.expertise import ExpertiseIndex, component_scores
    conn = sqlite3.connect(str(get_settings().db_path))
    conn.row_factory = sqlite3.Row
    idx = ExpertiseIndex(conn)
    top = idx.search("graph attention networks molecular property prediction", 3)
    ids = [h.author_id for h in top] + ["A9999-not-there"]
    r = component_scores(idx, ["graph attention networks", "zzz unmatched words"], ids)
    first = r["authors"][0]["scores"][0]
    assert 0 < first["score"] <= 100 and first["evidence"]
    own = {w for (w,) in conn.execute("SELECT work_id FROM authorships WHERE author_id=?", (ids[0],))}
    assert {e["work_id"] for e in first["evidence"]} <= own  # evidence = this author's papers
    assert r["supporting_papers"]["zzz unmatched words"] == 0
    assert all(a["scores"][1]["score"] == 0 for a in r["authors"])
    assert r["authors"][-1]["scores"][0] == {"component": "graph attention networks", "score": 0, "evidence": []}


# ---------------------------------------------------------------- end to end --
def test_run_produces_coverage_and_a_conflict_free_panel(env, ground_truth):
    _, _, _, v = run_to_gate(env, "MS-001")
    cov = v["expertise_coverage"]
    assert cov and not cov.get("error") and cov["components"]
    members = cov["panel"]["members"]
    assert members and len(members) <= v["policy"]["panel_size"]
    for m in members:
        assert v["reports"][m["author_id"]]["verdict"] == "CLEAR"
        assert not v["reports"][m["author_id"]]["overloaded"]
    assert set(cov["matrix"]) == set(v["reports"])
    planted = {cid for cid, lab in ground_truth["MS-001"]["labels"].items() if lab["verdict@3"] == "CONFLICT"}
    assert not planted & {m["author_id"] for m in members}


def test_panel_endpoint(server):  # noqa: F811
    rid = requests.post(server + "/api/runs", json={"manuscript_id": "MS-001"}).json()["run_id"]
    v = wait(server, rid)
    conflict = next(cid for cid, r in v["reports"].items() if r["verdict"] == "CONFLICT")
    r = requests.post(f"{server}/api/runs/{rid}/panel", json={"size": 2})
    assert r.status_code == 200 and len(r.json()["members"]) <= 2
    r = requests.post(f"{server}/api/runs/{rid}/panel", json={"include": [conflict]})
    assert r.status_code == 422 and "CONFLICT" in r.json()["error"]
    assert requests.post(f"{server}/api/runs/{rid}/panel", json={"size": 99}).status_code == 422
    assert requests.post(f"{server}/api/runs/nope/panel", json={}).status_code == 404


def test_labels_a_model_appends_are_stripped_from_component_names():
    t = heuristic_topics("A title here", "Some abstract text about graphs.", ["graph learning", "chemistry"])
    t.components = [ResearchComponent(name="drought monitoring application", kind="application"),
                    ResearchComponent(name="open-domain question answering secondary task", kind="application"),
                    ResearchComponent(name="Drought monitoring", kind="application"),  # duplicate after cleaning
                    ResearchComponent(name="multi-task learning", kind="method"),
                    ResearchComponent(name="domain adaptation", kind="method")]
    names = [c.name for c in components_for({"title": "x", "abstract": "y", "keywords": []}, t)]
    assert names == ["drought monitoring", "open-domain question answering", "multi-task learning",
                     "domain adaptation"]
