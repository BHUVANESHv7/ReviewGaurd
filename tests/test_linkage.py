"""Step 2: record linkage. Records that are probably the same person are linked by a deterministic job; a
conflict found only through a linked record is UNVERIFIED ("likely conflict via linked record ...") by default,
or CONFLICT when policy.linked_record_verdict says so. 'Possible' links never give more than UNVERIFIED."""
import json
import sqlite3

import pytest

from app.config import get_settings
from app.conflict.rules import AuthorContext, CandidateData, LinkedCandidate, ManuscriptContext, evaluate
from app.db import init_db
from app.linkage import classify, compatible, find_links, link_database
from app.schemas import (
    Affiliation, AuthorRecord, CoauthorLink, LinkedRecord, LinkedRecordsResult, Policy, ReviewerLoad, Verdict,
)
from data import oracle
from tests.test_mcp import go
from tests.test_workflow import run_to_gate

P = Policy()


# ------------------------------------------------------------- the linkage job --
def _db(tmp_path):
    path = tmp_path / "l.db"
    init_db(path)
    c = sqlite3.connect(path)
    c.execute("INSERT INTO institutions VALUES ('I1','ror-1','Inst One','XX','one.edu')")
    return path, c


def _author(c, aid, name, orcid=None, field="nlp"):
    from app.text import name_key
    c.execute("INSERT INTO authors VALUES (?,?,?,?,?,?)", (aid, name, name_key(name), orcid, None, field))


def _paper(c, wid, authors, year=2024):
    c.execute("INSERT INTO works VALUES (?,?,?,?,?,?)", (wid, "T", "", year, None, "nlp"))
    c.executemany("INSERT INTO authorships VALUES (?,?,?)", [(wid, a, i) for i, a in enumerate(authors)])


def test_name_compatibility_includes_family_name_first():
    assert compatible("M. Okafor", "Maya Okafor")
    assert compatible("Okafor Maya", "M. Okafor")
    assert not compatible("Maya Okafor", "Mina Okafor")


def test_classify_thresholds():
    assert classify(3, False, False) == "same_person"
    assert classify(2, True, False) == "same_person"
    assert classify(2, False, True) == "possible"
    assert classify(0, True, True) == "possible"
    assert classify(0, False, True) is None


def test_split_record_is_linked_and_clustered(tmp_path):
    path, c = _db(tmp_path)
    _author(c, "A1", "Maya Okafor", orcid="0000-1")
    _author(c, "A2", "M. Okafor")
    for x in ("B1", "B2", "B3"):
        _author(c, x, f"Co {x}")
    _paper(c, "W1", ["A1", "B1", "B2", "B3"])
    _paper(c, "W2", ["A2", "B1", "B2", "B3"])
    c.commit()
    counts = link_database(c)
    assert counts == {"same_person": 1, "possible": 0, "clustered_records": 2}
    assert c.execute("SELECT cluster_id FROM author_clusters WHERE author_id='A2'").fetchone()[0] == "A1"
    assert c.execute("SELECT COUNT(*) FROM record_links").fetchone()[0] == 2  # both directions


def test_never_linked_different_orcids_same_paper_or_only_large_papers(tmp_path):
    path, c = _db(tmp_path)
    _author(c, "A1", "Maya Okafor", orcid="0000-1")
    _author(c, "A2", "Maya Okafor", orcid="0000-2")      # different ORCIDs
    _author(c, "A3", "M. Okafor")                         # on a paper with A1: not the same person
    _author(c, "A4", "Maya Okafor")                       # shares co-authors only through a 30-author paper
    big = [f"X{i}" for i in range(28)]
    for x in ["B1", "B2", "B3"] + big:
        _author(c, x, f"Co {x}")
    _paper(c, "W1", ["A1", "B1", "B2", "B3"])
    _paper(c, "W2", ["A2", "B1", "B2", "B3"])
    _paper(c, "W3", ["A3", "A1", "B1", "B2", "B3"])
    _paper(c, "W4", ["A4"] + big[:28] + ["B9"])
    _paper(c, "W5", ["A1"] + big[:28] + ["B8"])
    c.commit()
    pairs = {(l.a, l.b) for l in find_links(c)}
    assert ("A1", "A2") not in pairs and ("A1", "A3") not in pairs and ("A1", "A4") not in pairs


def test_score_linkage_counts_precision_recall_and_collisions():
    rp = {"A1": "P1", "A2": "P1", "A3": "P2", "A4": "P3"}
    noise = [{"type": "name_collision", "persons": ["P2", "P3"]}]
    s = oracle.score_linkage([("A1", "A2", "same_person"), ("A3", "A4", "possible")], rp, noise)
    assert s["same_person"] == {"links": 1, "correct": 1, "wrong": 0, "precision": 1.0, "recall": 1.0,
                                "wrong_within_name_collisions": 0}
    assert s["possible"]["wrong"] == 1 and s["possible"]["wrong_within_name_collisions"] == 1


# ------------------------------------------------------------------- the rules --
def aff(iid, start, end=None):
    return Affiliation(institution_id=iid, ror_id=f"ror-{iid}", name=f"Inst {iid}", email_domain="x.edu",
                       start_year=start, end_year=end)


def paper(cid, year=2025, wid="W1"):
    return CoauthorLink(coauthor_id=cid, coauthor_name=cid, work_id=wid, title="Joint paper", year=year)


def lrec(aid="A9", strength="same_person"):
    return LinkedRecord(author_id=aid, name="M. Cand", strength=strength, reason="3 shared co-author(s)")


def ms_ctx(extra=()):
    a = AuthorContext(author_id="M1", name="Ms Author", affiliations=[aff("I1", 2015)], coauthor_ids=set())
    return ManuscriptContext(submitted_year=2026, authors=[a, *extra])


def cand(linked=(), links=()):
    return CandidateData(candidate_id="C1", name="Cand", record=AuthorRecord(author_id="C1", name="Cand", orcid="0"),
                         coauthor_links=list(links), affiliations=[aff("I9", 2010)],
                         load=ReviewerLoad(author_id="C1", active_reviews=0, completed_last_year=0, known=True),
                         sources=["search"], linked=list(linked))


def test_conflict_on_the_candidates_linked_record_is_unverified_by_default():
    c = cand(linked=[LinkedCandidate(link=lrec(), coauthor_links=[paper("M1")], affiliations=[])])
    r = evaluate(c, ms_ctx(), P)
    assert r.verdict == Verdict.UNVERIFIED
    h = next(h for h in r.hits if h.rule_id == "R1")
    assert h.message.startswith("Likely conflict via linked record A9")
    kinds = {e.kind for e in h.evidence}
    assert kinds == {"paper", "identity"}  # the paper itself and the evidence for the link
    assert h.evidence[0].with_author_id == "M1"
    assert next(x for x in r.checks if x.rule_id == "R1").status == "hit"


def test_policy_conflict_trusts_same_person_links_but_not_possible_ones():
    strict = Policy(linked_record_verdict="CONFLICT")
    c = cand(linked=[LinkedCandidate(link=lrec(), coauthor_links=[paper("M1")], affiliations=[])])
    assert evaluate(c, ms_ctx(), strict).verdict == Verdict.CONFLICT
    c = cand(linked=[LinkedCandidate(link=lrec(strength="possible"), coauthor_links=[paper("M1")], affiliations=[])])
    r = evaluate(c, ms_ctx(), strict)
    assert r.verdict == Verdict.UNVERIFIED
    assert r.hits[0].message.startswith("Possible conflict via possibly linked record A9")


def test_conflict_on_an_authors_linked_record():
    other = AuthorContext(author_id="M9", name="M. Author", affiliations=[], coauthor_ids=set(),
                          via_id="M1", via_name="Ms Author", link=lrec("M9"))
    r = evaluate(cand(links=[paper("M9")]), ms_ctx([other]), P)
    assert r.verdict == Verdict.UNVERIFIED
    h = r.hits[0]
    assert "linked record M9" in h.message
    assert h.evidence[0].with_author_id == "M1" and h.evidence[0].with_author_name == "Ms Author"


def test_direct_conflict_is_not_repeated_or_weakened_by_a_link():
    c = cand(links=[paper("M1")],
             linked=[LinkedCandidate(link=lrec(), coauthor_links=[paper("M1")], affiliations=[])])
    r = evaluate(c, ms_ctx(), P)
    assert r.verdict == Verdict.CONFLICT and [h.rule_id for h in r.hits] == ["R1"]


def test_a_flag_through_a_link_stays_a_flag():
    c = cand(linked=[LinkedCandidate(link=lrec(), coauthor_links=[], affiliations=[aff("I1", 2018, 2024)])])
    r = evaluate(c, ms_ctx(), P)
    assert r.verdict == Verdict.FLAG and r.hits[0].rule_id == "R3"
    assert r.hits[0].message.startswith("Via linked record A9 (same person)")


def test_r4_counts_a_bridge_with_two_records_once():
    a = AuthorContext(author_id="M1", name="Ms Author", affiliations=[], coauthor_ids={"B1", "B2"},
                      coauthor_clusters={"B1": "B1", "B2": "B1"})
    ms = ManuscriptContext(submitted_year=2026, authors=[a])
    links = [CoauthorLink(coauthor_id="B1", coauthor_name="B", work_id="W1", title="t", year=2025,
                          coauthor_cluster="B1"),
             CoauthorLink(coauthor_id="B2", coauthor_name="B.", work_id="W2", title="t", year=2025,
                          coauthor_cluster="B1")]
    assert evaluate(cand(links=links), ms, P).verdict == Verdict.CLEAR  # one person, not two shared co-authors


# --------------------------------------------------------------- end to end --
def _split_candidate(ground_truth):
    """Move the planted R1 candidate's joint papers with MS-001's authors to a second record, and link it."""
    cid = "A0483"
    authors = ground_truth["MS-001"]["author_ids"]
    c = sqlite3.connect(str(get_settings().db_path))
    name = c.execute("SELECT name FROM authors WHERE id=?", (cid,)).fetchone()[0]
    c.execute("INSERT INTO authors VALUES ('A9999', ?, ?, NULL, NULL, 'gnn')",
              (f"{name[0]}. {name.split()[-1]}", f"{name[0].lower()} {name.split()[-1].lower()}"))
    joint = [r[0] for r in c.execute(
        f"SELECT work_id FROM authorships WHERE author_id=? AND work_id IN (SELECT work_id FROM authorships "
        f"WHERE author_id IN ({','.join('?' * len(authors))}))", (cid, *authors))]
    assert joint
    c.executemany("UPDATE authorships SET author_id='A9999' WHERE work_id=? AND author_id=?",
                  [(w, cid) for w in joint])
    ev = json.dumps({"shared_coauthors": [], "shared_institutions": [], "same_field": True})
    c.executemany("INSERT INTO record_links VALUES (?,?,?,?)",
                  [(cid, "A9999", "same_person", ev), ("A9999", cid, "same_person", ev)])
    c.executemany("INSERT INTO author_clusters VALUES (?,?)", [(cid, cid), ("A9999", cid)])
    c.commit()
    c.close()
    return cid


def _report(v, cid):
    return v["reports"][cid]


@pytest.mark.parametrize("setting,expected", [(None, "UNVERIFIED"), ("CONFLICT", "CONFLICT")])
def test_split_candidate_conflict_is_found_through_the_link(env, ground_truth, setting, expected):
    cid = _split_candidate(ground_truth)
    overrides = {"linked_record_verdict": setting} if setting else {}
    _, _, _, v = run_to_gate(env, "MS-001", overrides)
    r = _report(v, cid)
    assert r["verdict"] == expected
    r1 = next(h for h in r["hits"] if h["rule_id"] == "R1")
    assert "linked record A9999" in r1["message"]


def test_without_links_the_split_conflict_is_missed(env, ground_truth):
    """The failure the linkage fixes: the joint paper sits on the other record, so nothing is found."""
    cid = _split_candidate(ground_truth)
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("DELETE FROM record_links")
    c.execute("DELETE FROM author_clusters")
    c.commit()
    c.close()
    _, _, _, v = run_to_gate(env, "MS-001")
    assert not any(h["rule_id"] == "R1" for h in _report(v, cid)["hits"])


def test_get_linked_records_tool_and_old_databases(env):
    async def fn(box, store):
        return await box.call("get_linked_records", {"author_id": "A0001"}, LinkedRecordsResult)
    assert go(env, fn).links == []  # nothing linked yet
    c = sqlite3.connect(str(get_settings().db_path))
    c.execute("DROP TABLE record_links")  # a database created before linkage existed
    c.commit()
    c.close()
    assert go(env, fn).links == []
