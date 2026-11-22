"""Unit tests for the pure conflict rules (no I/O)."""
from app.conflict.rules import AuthorContext, CandidateData, ManuscriptContext, evaluate
from app.schemas import Affiliation, AuthorRecord, CoauthorLink, Policy, ReviewerLoad, Verdict

P = Policy()


def aff(iid, start, end=None, dom="uni.edu"):
    return Affiliation(institution_id=iid, ror_id=f"ror-{iid}", name=f"Inst {iid}", email_domain=dom,
                       start_year=start, end_year=end)


def ms(**kw):
    a = AuthorContext(author_id="M1", name="Ms Author", affiliations=[aff("I1", 2015)],
                      coauthor_ids=kw.pop("ms_coauthors", set()))
    return ManuscriptContext(submitted_year=2026, authors=[a], **kw)


def cand(**kw):
    base = dict(candidate_id="C1", name="Cand", record=AuthorRecord(author_id="C1", name="Cand", orcid="0000"),
                coauthor_links=[], affiliations=[aff("I9", 2010)], load=ReviewerLoad(
                    author_id="C1", active_reviews=0, completed_last_year=0, known=True), sources=["search"])
    base.update(kw)
    return CandidateData(**base)


def link(cid, year, wid="W1"):
    return CoauthorLink(coauthor_id=cid, coauthor_name=cid, work_id=wid, title="Paper", year=year, doi="10.1/x")


def test_clean_candidate_is_clear():
    r = evaluate(cand(), ms(), P)
    assert r.verdict == Verdict.CLEAR and r.hits == []


def test_r1_recent_coauthor_is_conflict_with_evidence():
    r = evaluate(cand(coauthor_links=[link("M1", 2025)]), ms(), P)
    assert r.verdict == Verdict.CONFLICT
    assert r.hits[0].rule_id == "R1" and r.hits[0].evidence[0].doi == "10.1/x"


def test_r1_window_edge_depends_on_policy():
    c = cand(coauthor_links=[link("M1", 2022)])  # 4 years before 2026
    assert evaluate(c, ms(), Policy(coauthor_window_years=3)).verdict == Verdict.CLEAR
    assert evaluate(c, ms(), Policy(coauthor_window_years=5)).verdict == Verdict.CONFLICT


def test_r2_same_current_institution():
    r = evaluate(cand(affiliations=[aff("I1", 2020)]), ms(), P)
    assert r.verdict == Verdict.CONFLICT and r.hits[0].rule_id == "R2"


def test_r3_recent_past_institution_flags_but_old_one_does_not():
    recent = evaluate(cand(affiliations=[aff("I1", 2016, 2024), aff("I9", 2024)]), ms(), P)
    assert recent.verdict == Verdict.FLAG and recent.hits[0].rule_id == "R3"
    old = evaluate(cand(affiliations=[aff("I1", 2010, 2016), aff("I9", 2016)]), ms(), P)
    assert old.verdict == Verdict.CLEAR


def test_r4_second_degree_needs_threshold():
    two = cand(coauthor_links=[link("B1", 2025, "W1"), link("B2", 2025, "W2")])
    one = cand(coauthor_links=[link("B1", 2025, "W1")])
    m = ms(ms_coauthors={"B1", "B2"})
    assert evaluate(two, m, P).verdict == Verdict.FLAG
    assert evaluate(one, m, P).verdict == Verdict.CLEAR
    assert evaluate(two, m, Policy(second_degree_enabled=False)).verdict == Verdict.CLEAR


def test_r5_candidate_is_author():
    r = evaluate(cand(candidate_id="M1"), ms(), P)
    assert r.verdict == Verdict.CONFLICT and r.hits[0].rule_id == "R5"


def test_r6_missing_data_is_never_clear():
    assert evaluate(cand(affiliations=[]), ms(), P).verdict == Verdict.UNVERIFIED
    assert evaluate(cand(record=None), ms(), P).verdict == Verdict.UNVERIFIED
    assert evaluate(cand(fetch_errors={"coauthors": "TIMEOUT"}), ms(), P).verdict == Verdict.UNVERIFIED
    twin = AuthorRecord(author_id="C1", name="Cand", orcid=None, same_name_ids=["C2"])
    assert evaluate(cand(record=twin), ms(), P).verdict == Verdict.UNVERIFIED


def test_r6_ambiguous_name_with_orcid_is_fine():
    rec = AuthorRecord(author_id="C1", name="Cand", orcid="0000-1", same_name_ids=["C2"])
    assert evaluate(cand(record=rec), ms(), P).verdict == Verdict.CLEAR


def test_conflict_beats_unverified():
    r = evaluate(cand(affiliations=[], coauthor_links=[link("M1", 2025)]), ms(), P)
    assert r.verdict == Verdict.CONFLICT


def test_r7_suggested_reviewer_email_checks():
    base = dict(sources=["suggested"], affiliations=[aff("I9", 2010, dom="real.edu")])
    assert evaluate(cand(suggested_email="x@gmail.com", **base), ms(), P).verdict == Verdict.FLAG
    assert evaluate(cand(suggested_email="x@other.org", **base), ms(), P).verdict == Verdict.FLAG
    assert evaluate(cand(suggested_email="x@real.edu", **base), ms(), P).verdict == Verdict.CLEAR
    # same free-mail address on a search-only candidate is irrelevant
    assert evaluate(cand(suggested_email="x@gmail.com"), ms(), P).verdict == Verdict.CLEAR


def test_unresolved_manuscript_author_downgrades_clear():
    r = evaluate(cand(), ms(unresolved_authors=["Ghost Author"]), P)
    assert r.verdict == Verdict.UNVERIFIED


def test_unresolved_manuscript_author_also_lifts_flag_but_keeps_its_evidence():
    # R3 flag with the known author; conflicts with the unidentified author are unchecked, so it may be worse
    r = evaluate(cand(affiliations=[aff("I1", 2016, 2024), aff("I9", 2024)]), ms(unresolved_authors=["Ghost"]), P)
    assert r.verdict == Verdict.UNVERIFIED
    assert [h.rule_id for h in r.hits] == ["R3", "R6"] and r.hits[0].verdict == Verdict.FLAG
    conflict = evaluate(cand(coauthor_links=[link("M1", 2025)]), ms(unresolved_authors=["Ghost"]), P)
    assert conflict.verdict == Verdict.CONFLICT and all(h.rule_id != "R6" for h in conflict.hits)


def test_r8_overload_is_flagged_but_not_a_verdict():
    busy = ReviewerLoad(author_id="C1", active_reviews=5, completed_last_year=0, known=True)
    r = evaluate(cand(load=busy), ms(), P)
    assert r.verdict == Verdict.CLEAR and r.overloaded
