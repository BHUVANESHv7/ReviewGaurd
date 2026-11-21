"""Verification coverage (#1): per reviewer, per run, and journal-wide blind spots from declarations."""
import asyncio

from app.conflict.coverage import journal_coverage, report_coverage, run_coverage, skip_kind
from app.conflict.reconcile import reconcile
from app.conflict.rules import evaluate
from app.jobs import run_view
from app.schemas import AuthorRecord, Declaration, DeclaredItem, Policy
from tests.test_reconciliation_service import finished_ms003
from tests.test_rules import P, aff, cand, link, ms


def cov(c=None, m=None, p=P):
    return report_coverage(evaluate(c or cand(), m or ms(), p))


# --------------------------------------------------------------- reviewer --
def test_clean_reviewer_is_complete_and_r7_does_not_count():
    c = cov()
    assert c.complete and c.ran == 7 and c.applicable == 7 and c.not_applicable == ["R7"]


def test_missing_affiliations_lower_coverage():
    c = cov(cand(affiliations=[]))
    assert not c.complete and [x.rule_id for x in c.missing_data] == ["R2", "R3"]
    assert c.ran == 5 and c.applicable == 7 and "no affiliation" in c.missing_data[0].summary


def test_failed_lookup_lowers_coverage():
    c = cov(cand(coauthor_links=None, fetch_errors={"coauthors": "TRANSIENT: down"}))
    assert [x.rule_id for x in c.missing_data] == ["R1", "R4"] and not c.complete


def test_unresolved_person_misses_every_data_check():
    c = cov(cand(record=None, sources=["suggested"], suggested_email="x@gmail.com"))
    assert [x.rule_id for x in c.missing_data] == ["R1", "R2", "R3", "R4", "R7"] and c.ran == 3


def test_checks_disabled_by_policy_do_not_lower_coverage():
    c = cov(p=Policy(institution_window_years=0, second_degree_enabled=False))
    assert c.complete and c.disabled_by_policy == ["R3", "R4"] and c.applicable == 5


def test_unidentified_manuscript_author_makes_coverage_incomplete():
    c = cov(m=ms(unresolved_authors=["Jordan Unknownperson"]))
    assert not c.complete and c.unchecked_authors == ["Jordan Unknownperson"] and not c.missing_data


def test_every_skip_reason_the_rules_produce_is_classified():
    scenarios = [cand(), cand(affiliations=[]), cand(affiliations=None, fetch_errors={"affiliations": "x"}),
                 cand(coauthor_links=None, fetch_errors={"coauthors": "x"}), cand(load=None),
                 cand(record=None, sources=["suggested"], suggested_email="a@b.org"),
                 cand(sources=["suggested"]), cand(sources=["suggested"], suggested_email="a@b.org")]
    policies = [P, Policy(institution_window_years=0, second_degree_enabled=False)]
    reasons = {c.summary for s in scenarios for p in policies for c in evaluate(s, ms(), p).checks
               if c.status == "skipped"}
    expected = {
        "Skipped: person not found in the author database": "missing_data",
        "Skipped: affiliation lookup failed": "missing_data",
        "Skipped: no affiliation on record": "missing_data",
        "Skipped: co-author lookup failed": "missing_data",
        "Skipped: review load unknown": "missing_data",
        "Skipped: disabled by policy (window is 0 years)": "policy",
        "Skipped: disabled by policy": "policy",
        "Skipped: not an author-suggested reviewer": "not_applicable",
        "Skipped: no email given with the suggestion": "not_applicable",
    }
    assert reasons == set(expected), "a new skip reason needs a coverage classification"
    assert {r: skip_kind(r) for r in reasons} == expected


# -------------------------------------------------------------------- run --
def test_run_coverage_counts_vetted_and_invited():
    reports = {"C1": evaluate(cand(), ms(), P).model_dump(mode="json"),
               "C2": evaluate(cand(candidate_id="C2", affiliations=[],
                                   record=AuthorRecord(author_id="C2", name="Two", orcid="1")), ms(), P)
               .model_dump(mode="json")}
    r = run_coverage(reports, invited=["C1", "C2", "gone"])
    assert r == {"vetted": 2, "complete": 1, "missing_by_rule": {"R2": 1, "R3": 1}, "lookup_failures": 0,
                 "unchecked_authors": [], "invited": 2, "invited_complete": 1}


# ---------------------------------------------------------------- journal --
def test_journal_coverage_measures_declared_relationships_against_our_data():
    def rec(c, *items):
        d = Declaration(reviewer_id="C1", items=[DeclaredItem(**i) for i in items])
        return {"run_id": "run-1", "manuscript_id": "MS-X", "checked_at": 1.0,
                "reconciliation": reconcile(d, evaluate(c, ms(), P), submitted_year=2026, policy=P)}
    rows = [
        rec(cand(coauthor_links=[link("M1", 2025)]), {"type": "coauthorship", "author_name": "Ms Author"}),
        rec(cand(), {"type": "coauthorship", "author_name": "Ms Author", "year": 2025}),          # gap: not found
        rec(cand(affiliations=[]), {"type": "institution", "author_name": "Ms Author"}),          # gap: skipped
        rec(cand(), {"type": "family"}, {"type": "coauthorship", "author_name": "Ms Author", "year": 2010}),
    ]
    j = journal_coverage(rows)
    assert (j["detectable_declared"], j["confirmed_by_data"], j["blind_spots"]) == (3, 1, 2)
    assert (j["outside_data"], j["outside_policy"], j["undeclared_found"]) == (1, 1, 0)
    assert j["by_kind"] == {"coauthorship": {"declared": 2, "confirmed": 1, "not_found": 1, "check_skipped": 0},
                            "institution": {"declared": 1, "confirmed": 0, "not_found": 0, "check_skipped": 1}}
    assert {b["gap_reason"] for b in j["blind_spot_list"]} == {"not_found", "check_skipped"}
    assert journal_coverage([])["detectable_declared"] == 0


# ------------------------------------------------------------ integration --
def test_coverage_on_a_finished_and_reconciled_run(env, ground_truth):
    store, jm, rid, who = finished_ms003(env, ground_truth)
    asyncio.run(jm.reconcile(rid))
    c = run_view(store, rid)["coverage"]
    assert c["invited"] == 5 and c["vetted"] >= c["invited"] and c["complete"] <= c["vetted"]
    rows = store.query("SELECT c.run_id, r.manuscript_id, c.result AS reconciliation, c.checked_at "
                       "FROM reconciliations c JOIN runs r ON r.id = c.run_id")
    import json
    j = journal_coverage([{**r, "reconciliation": json.loads(r["reconciliation"])} for r in rows])
    # MS-003: R3 institution and R4 co-authorship confirmed; the S_ok co-authorship is missing from our data
    assert (j["detectable_declared"], j["confirmed_by_data"], j["blind_spots"]) == (3, 2, 1)
    assert j["blind_spot_list"][0]["reviewer_id"] == who["ok"]
