"""Declaration Reconciliation 2.0, phase 3: the deterministic comparison engine and its safety rules."""
import json
import sqlite3

from app.config import get_settings
from app.conflict.declarations import (
    DISCREPANCY, MATCH, REQUIRES_REVIEW, UNVERIFIED, Evidence, compare, compare_one, opens_case,
)
from app.schemas import Policy
from tests.conftest import login_session
from tests.test_auth import invited_reviewers, live  # noqa: F401  (fixture reuse)
from tests.test_declaration_form import answers, my_invitation

P = Policy()
Q = {q.id: {"id": q.id, "text": q.text, "checkable": q.checkable} for q in P.declarations.questions}


def aff(iid, start, end=None, via=None, strength=None):
    return {"institution_id": iid, "name": f"Inst {iid}", "start_year": start, "end_year": end, "via_record": via,
            "link_strength": strength}


def ev(**kw):
    base = dict(reviewer_id="R", submitted_year=2026, coauthor_links=[], affiliations=[aff("I9", 2015)],
                authors=[{"author_id": "M1", "name": "Ms Author", "owner_name": "Ms Author", "via_id": None,
                          "link_strength": None, "affiliations": [aff("I1", 2012)]}])
    base.update(kw)
    return Evidence(**base)


def paper(year, cid="M1", via=None, strength=None, wid="W1"):
    return {"work_id": wid, "title": "A joint paper", "year": year, "doi": "10.1/x", "coauthor_id": cid,
            "via_record": via, "link_strength": strength}


def st(qid, answer, e, details="x"):
    return compare_one(Q[qid], {"answer": answer, "details": details}, e, P)


# --------------------------------------------------------- the status table --
def test_no_and_no_link_with_complete_data_is_match():
    assert st("coauthorship", "no", ev())["status"] == MATCH
    assert st("institution", "no", ev())["status"] == MATCH


def test_no_but_a_link_in_scope_is_discrepancy_with_evidence():
    it = st("coauthorship", "no", ev(coauthor_links=[paper(2025)]))
    assert it["status"] == DISCREPANCY
    e = it["evidence"][0]
    assert e["title"] == "A joint paper" and e["year"] == 2025 and e["doi"] == "10.1/x"
    assert e["with_author"] == "Ms Author" and "get_coauthors" in e["source"] and it["rule"].startswith("R1")


def test_yes_and_the_link_found_is_match_with_details():
    it = st("coauthorship", "yes", ev(coauthor_links=[paper(2025)]), details="Paper in 2025")
    assert it["status"] == MATCH and it["details"] == "Paper in 2025" and it["evidence"]


def test_yes_without_evidence_or_uncheckable_is_requires_review():
    assert st("coauthorship", "yes", ev())["status"] == REQUIRES_REVIEW
    for q in ("personal", "financial", "professional"):
        assert st(q, "yes", ev())["status"] == REQUIRES_REVIEW


def test_no_to_an_uncheckable_question_is_unverified():
    for q in ("personal", "financial", "professional"):
        assert st(q, "no", ev())["status"] == UNVERIFIED


def test_ambiguous_identity_failed_lookup_or_missing_data_is_unverified():
    assert st("coauthorship", "no", ev(identity_ambiguous=True))["status"] == UNVERIFIED
    assert st("coauthorship", "no", ev(failures=["get_coauthors failed"]))["status"] == UNVERIFIED
    assert st("coauthorship", "no", ev(coauthor_links=None))["status"] == UNVERIFIED
    assert st("institution", "no", ev(affiliations=[]))["status"] == UNVERIFIED
    assert st("coauthorship", "no", ev(unresolved_authors=["Unknown Person"]))["status"] == UNVERIFIED


def test_only_a_possible_record_link_is_requires_review():
    it = st("coauthorship", "no", ev(coauthor_links=[paper(2025, via="R2", strength="possible")]))
    assert it["status"] == REQUIRES_REVIEW and "possibly linked" in " ".join(it["notes"])


def test_a_same_person_linked_record_counts_as_evidence():
    it = st("coauthorship", "no", ev(coauthor_links=[paper(2025, via="R2", strength="same_person")]))
    assert it["status"] == DISCREPANCY and "record linkage" in " ".join(it["notes"])


def test_free_text_is_requires_review():
    items = compare(list(Q.values()), {}, "I reviewed their grant last year.", ev(), P)
    assert items[-1]["question_id"] == "free_text" and items[-1]["status"] == REQUIRES_REVIEW


# ------------------------------------------------------------------ scope --
def test_institution_scope_is_current_or_past_and_flags_outside_the_window():
    old = ev(affiliations=[aff("I1", 2016, 2019)], authors=[{"author_id": "M1", "name": "A", "owner_name": "A",
                                                             "via_id": None, "link_strength": None,
                                                             "affiliations": [aff("I1", 2018, 2021)]}])
    it = st("institution", "no", old)
    assert it["status"] == DISCREPANCY and it["outside_policy_window"]
    assert "Outside the policy window" in " ".join(it["notes"])
    assert it["evidence"][0]["start"] == 2018 and it["evidence"][0]["end"] == 2019


def test_coauthorship_scope_is_the_question_window():
    assert st("coauthorship", "no", ev(coauthor_links=[paper(2019)]))["status"] == MATCH  # older than 3 years


# ----------------------------------------------------------- safety rules --
def test_what_opens_a_case():
    qs = list(Q.values())
    mk = lambda qid, status: [{"question_id": qid, "status": status}]  # noqa: E731
    assert opens_case(mk("coauthorship", DISCREPANCY), qs)
    assert opens_case(mk("personal", REQUIRES_REVIEW), qs)
    assert opens_case(mk("coauthorship", UNVERIFIED), qs)          # data we can normally check was missing
    assert not opens_case(mk("personal", UNVERIFIED), qs)          # an attestation nobody can check
    assert not opens_case(mk("coauthorship", UNVERIFIED), qs, case_on_unverified=False)
    assert not opens_case(mk("coauthorship", MATCH) + mk("institution", MATCH), qs)


def test_unverified_is_never_a_match():
    for e in (ev(identity_ambiguous=True), ev(failures=["x"])):
        assert st("coauthorship", "no", e)["status"] != MATCH


# --------------------------------------------------------------- end to end --
def _accept_and_declare(live, user, password, **over):
    s = login_session(live, username=user, password=password)
    iid = my_invitation(s, live)
    s.post(f"{live}/api/reviewer/invitations/{iid}/respond", json={"response": "accepted"})
    r = s.post(f"{live}/api/reviewer/invitations/{iid}/declaration", json={"answers": answers(**over)})
    assert r.status_code == 201, r.text
    return s, iid, r.json()["declaration"]


def test_a_clean_no_declaration_is_cleared_and_unlocks_the_manuscript(env, live):  # noqa: F811
    (u1, p1, a1), _ = invited_reviewers(env)
    s, iid, st_ = _accept_and_declare(live, u1, p1)
    c = sqlite3.connect(str(get_settings().db_path))
    items = json.loads(c.execute("SELECT items FROM declaration_results").fetchone()[0])
    assert {i["question_id"]: i["status"] for i in items}["coauthorship"] == MATCH
    assert st_["status"] == "cleared" and st_["manuscript_access"]
    m = s.get(f"{live}/api/reviewer/invitations/{iid}/manuscript")
    assert m.status_code == 200 and m.json()["title"]


def test_recheck_at_declaration_catches_a_link_added_after_selection(env, live, ground_truth):  # noqa: F811
    (u1, p1, a1), _ = invited_reviewers(env)
    author = ground_truth["MS-001"]["author_ids"][0]
    c = sqlite3.connect(str(get_settings().db_path))
    verdict_before = c.execute("SELECT verdict FROM conflict_reports WHERE candidate_id=?", (a1,)).fetchone()[0]
    c.execute("INSERT INTO works VALUES ('WNEW', 'A fresh joint paper', '', 2026, '10.9/new', 'gnn')")
    c.executemany("INSERT INTO authorships VALUES (?,?,?)", [("WNEW", a1, 0), ("WNEW", author, 1)])
    c.commit()
    s, iid, st_ = _accept_and_declare(live, u1, p1)
    items = json.loads(c.execute("SELECT items FROM declaration_results").fetchone()[0])
    co = next(i for i in items if i["question_id"] == "coauthorship")
    assert co["status"] == DISCREPANCY and co["evidence"][0]["doi"] == "10.9/new"
    # safety: a case is open, the manuscript stays locked, and the R1-R8 verdict was not touched
    assert st_["status"] in ("awaiting_you", "under_review") and not st_["manuscript_access"]
    assert s.get(f"{live}/api/reviewer/invitations/{iid}/manuscript").status_code == 403
    assert c.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 1
    assert c.execute("SELECT verdict FROM conflict_reports WHERE candidate_id=?", (a1,)).fetchone()[0] == verdict_before


def test_a_yes_to_an_uncheckable_question_opens_a_case(env, live):  # noqa: F811
    (u1, p1, _), _ = invited_reviewers(env)
    s, iid, st_ = _accept_and_declare(live, u1, p1, personal="My former PhD student, 2015-2019")
    assert st_["status"] == "under_review" and not st_["manuscript_access"]  # nothing to ask: the editor decides
