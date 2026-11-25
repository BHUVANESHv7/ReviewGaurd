"""Declaration Reconciliation 2.0: compare a reviewer's answers with independent evidence. Pure functions.

Each configured question gets exactly one status (deterministic; no LLM):

    reviewer says   evidence                                                   status
    No              no link, identity and data complete                        MATCH
    No              a link within the question's own scope                     DISCREPANCY
    Yes             the same kind of link found                                MATCH (details recorded)
    Yes             no link found, or the question cannot be checked           REQUIRES_REVIEW
    No              the question cannot be checked (personal, financial, ...)  UNVERIFIED
    any             identity ambiguous, lookup failed or data missing          UNVERIFIED
    any             only a "possible" record link shows the link               REQUIRES_REVIEW
    free text       (anything written)                                         REQUIRES_REVIEW

Scope is the question's own: co-authorship "in the last {window} years"; institution "currently or in the past", so
a shared institution outside the R3 window is still a DISCREPANCY for a "No", marked outside the policy window
(a factual mismatch rather than a conflict). Safety: a MATCH never makes anyone CLEAR (the R1-R8 verdict stands),
UNVERIFIED is never a match, and any DISCREPANCY or REQUIRES_REVIEW (or UNVERIFIED on a question our data can
check) opens a case for the editor.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MATCH, DISCREPANCY, REQUIRES_REVIEW, UNVERIFIED = "MATCH", "DISCREPANCY", "REQUIRES_REVIEW", "UNVERIFIED"
CHECKERS = ("coauthorship", "institution")  # questions our publication data can check


@dataclass
class Evidence:
    """Fresh evidence about one reviewer, gathered through authors-mcp (get_author, get_coauthors,
    get_affiliations, get_linked_records) and the manuscript authors' resolution."""
    reviewer_id: str
    submitted_year: int
    coauthor_links: list[dict] | None      # [{work_id, title, year, doi, coauthor_id, via_record, link_strength}]
    affiliations: list[dict] | None        # reviewer's (and same-person linked records'): [{name, institution_id,
                                           #   start_year, end_year, via_record, link_strength}]
    authors: list[dict]                    # manuscript authors: [{author_id, name, owner_name, affiliations,
                                           #   via_id, link_strength}]
    unresolved_authors: list[str] = field(default_factory=list)
    identity_ambiguous: bool = False
    failures: list[str] = field(default_factory=list)  # lookups that failed


def _owner(au: dict) -> str:
    return au.get("owner_name") or au["name"]


def coauthorship_links(ev: Evidence, window_years: int) -> list[dict]:
    """Papers co-authored with a manuscript author within the question's window."""
    ids = {a["author_id"]: a for a in ev.authors}
    since = ev.submitted_year - window_years
    out, seen = [], set()
    for link in ev.coauthor_links or []:
        au = ids.get(link["coauthor_id"])
        if au is None or link["year"] < since or (link["work_id"], _owner(au)) in seen:
            continue
        seen.add((link["work_id"], _owner(au)))
        strength = "possible" if "possible" in (link.get("link_strength"), au.get("link_strength")) else \
            ("same_person" if link.get("via_record") or au.get("via_id") else "direct")
        out.append({"kind": "paper", "title": link["title"], "year": link["year"], "doi": link.get("doi"),
                    "work_id": link["work_id"], "with_author": _owner(au), "strength": strength,
                    "source": f"authors-mcp get_coauthors (record {link.get('via_record') or ev.reviewer_id})"})
    return out


def institution_links(ev: Evidence, institution_window_years: int) -> list[dict]:
    """Institutions shared with a manuscript author at any time (current or past), with the overlap years."""
    now = ev.submitted_year
    cutoff = now - institution_window_years
    out, seen = [], set()
    for au in ev.authors:
        for aa in au.get("affiliations") or []:
            for ca in ev.affiliations or []:
                if ca["institution_id"] != aa["institution_id"]:
                    continue
                start = max(ca["start_year"], aa["start_year"])
                end = min(ca["end_year"] or now, aa["end_year"] or now)
                if start > end:
                    continue
                both_current = ca["end_year"] is None and aa["end_year"] is None
                key = (ca["institution_id"], _owner(au), start, end)
                if key in seen:
                    continue
                seen.add(key)
                strength = "possible" if "possible" in (ca.get("link_strength"), au.get("link_strength")) else \
                    ("same_person" if ca.get("via_record") or au.get("via_id") else "direct")
                out.append({"kind": "institution", "institution": ca["name"], "start": start, "end": end,
                            "current": both_current, "with_author": _owner(au), "strength": strength,
                            "outside_policy_window": not both_current and end < cutoff,
                            "source": f"authors-mcp get_affiliations (record {ca.get('via_record') or ev.reviewer_id})"})
    return out


def _rule(qid: str, policy) -> str:
    if qid == "coauthorship":
        return f"R1: co-authorship within {policy.coauthor_window_years} years is a CONFLICT"
    if qid == "institution":
        return (f"R2: same current institution is a CONFLICT; R3: an institution shared within "
                f"{policy.institution_window_years} years is a FLAG")
    return "Not visible in publication data: the editor judges the declaration"


def compare_one(q: dict, answer: dict | None, ev: Evidence, policy) -> dict:
    """Status of one question. `q` = {id, text, checkable}; `answer` = {answer: yes|no, details}."""
    said = (answer or {}).get("answer", "no")
    item = {"question_id": q["id"], "question": q["text"], "answer": said, "details": (answer or {}).get("details", ""),
            "evidence": [], "notes": [], "rule": _rule(q["id"], policy), "outside_policy_window": False}
    checkable = q.get("checkable") and q["id"] in CHECKERS
    if not checkable:
        if said == "yes":
            item.update(status=REQUIRES_REVIEW, notes=["Declared by the reviewer; publication data cannot show this "
                                                       "kind of relationship."])
        else:
            item.update(status=UNVERIFIED, notes=["Publication data cannot confirm this answer either way."])
        return item
    # what our data can check
    problems = list(ev.failures)
    if ev.identity_ambiguous:
        problems.append("the reviewer's identity is ambiguous (another record shares the name and there is no ORCID)")
    if ev.unresolved_authors:
        problems.append(f"{len(ev.unresolved_authors)} manuscript author(s) could not be identified")
    if q["id"] == "coauthorship":
        if ev.coauthor_links is None:
            problems.append("the co-author lookup failed")
        links = coauthorship_links(ev, policy.coauthor_window_years)
    else:
        if ev.affiliations is None:
            problems.append("the affiliation lookup failed")
        elif not ev.affiliations:
            problems.append("no affiliation is on record for the reviewer")
        if any(not (a.get("affiliations")) for a in ev.authors if not a.get("via_id")):
            problems.append("a manuscript author has no affiliation on record")
        links = institution_links(ev, policy.institution_window_years)
    firm = [x for x in links if x["strength"] != "possible"]
    possible = [x for x in links if x["strength"] == "possible"]
    item["evidence"] = firm + possible
    if firm and all(x.get("outside_policy_window") for x in firm):
        item["outside_policy_window"] = True
        item["notes"].append("Outside the policy window: likely a factual mismatch rather than a conflict.")
    if any(x["strength"] == "same_person" for x in firm):
        item["notes"].append("Found through another record of the same person (record linkage).")
    if said == "no":
        if firm:
            item["status"] = DISCREPANCY
        elif possible:
            item["status"] = REQUIRES_REVIEW
            item["notes"].append("Only a possibly linked record shows this link: the identity needs checking.")
        elif problems:
            item["status"] = UNVERIFIED
            item["notes"].append("Could not be verified: " + "; ".join(problems) + ".")
        else:
            item["status"] = MATCH
    else:  # yes
        if firm:
            item["status"] = MATCH
            item["notes"].append("The declared relationship is in our data (details recorded).")
        else:
            item["status"] = REQUIRES_REVIEW
            item["notes"].append("Declared by the reviewer but not in our data: new information for the editor."
                                 + (" (" + "; ".join(problems) + ")" if problems else ""))
    return item


def compare(questions: list[dict], answers: dict[str, dict], free_text: str, ev: Evidence, policy) -> list[dict]:
    items = [compare_one(q, answers.get(q["id"]), ev, policy) for q in questions]
    if (free_text or "").strip():
        items.append({"question_id": "free_text", "question": "Anything else to declare", "answer": "text",
                      "details": free_text.strip(), "status": REQUIRES_REVIEW, "evidence": [],
                      "notes": ["Free text is always read by the editor."], "rule": _rule("free_text", policy),
                      "outside_policy_window": False})
    return items


def opens_case(items: list[dict], questions: list[dict], case_on_unverified: bool = True) -> bool:
    """Any DISCREPANCY or REQUIRES_REVIEW opens a case; so does an UNVERIFIED on a question our data can check
    (identity ambiguous, lookup failed, data missing), unless the policy turns that off. An UNVERIFIED on a
    question no data can check is the reviewer's attestation: listed, never a match, but not a case by itself."""
    checkable = {q["id"] for q in questions if q.get("checkable") and q["id"] in CHECKERS}
    for it in items:
        if it["status"] in (DISCREPANCY, REQUIRES_REVIEW):
            return True
        if case_on_unverified and it["status"] == UNVERIFIED and it["question_id"] in checkable:
            return True
    return False


def summary(items: list[dict]) -> dict:
    out = {MATCH: 0, DISCREPANCY: 0, REQUIRES_REVIEW: 0, UNVERIFIED: 0}
    for it in items:
        out[it["status"]] += 1
    return out


# ------------------------------------------------------------------ clarification (reviewer-facing) --
# Neutral wording only: "please confirm", never "investigation", "violation" or "fraud". Many differences are
# data errors, so the message states what our records show and asks.
BANNED_WORDS = ("investigation", "violation", "fraud", "misconduct", "dishonest", "lied", "accus")


def clarification_message(item: dict) -> str:
    """The request sent to the reviewer for one DISCREPANCY (single-blind journals only)."""
    ev = next((e for e in item["evidence"] if e.get("strength") != "possible"), None)
    if ev is None:
        return "Our records differ from your answer to this question. Could you please confirm?"
    if ev["kind"] == "paper":
        doi = f", DOI {ev['doi']}" if ev.get("doi") else ""
        return (f"Our records show a co-authored paper from {ev['year']} (\"{ev['title']}\"{doi}). "
                f"Could you please confirm?")
    years = f"{ev['start']}" if ev["start"] == ev["end"] else f"{ev['start']}–{ev['end']}"
    return (f"Our records show that you and an author of this manuscript were both at {ev['institution']} "
            f"({years}). Could you please confirm?")


def is_neutral(text: str) -> bool:
    low = text.lower()
    return not any(w in low for w in BANNED_WORDS)


def mentions_identity(text: str, identities: list[str]) -> list[str]:
    """Which identifying strings (author names, family names, emails, institutions) a message contains."""
    low = text.lower()
    return [i for i in identities if i and len(i) > 2 and i.lower() in low]
