"""Conflict-of-interest rules R1-R8 as pure functions.

No I/O and no LLM here on purpose: rules must be predictable, unit-testable
and immune to prompt injection. The Conflict Checker agent gathers data via
MCP, then calls `evaluate()`.

Verdict order (strictest wins): CONFLICT > UNVERIFIED > FLAG > CLEAR.
Missing or ambiguous data produces UNVERIFIED, never CLEAR.
"""
from __future__ import annotations

from dataclasses import dataclass, field

LOOKUP_FAILED = "Some checks could not run because a data lookup failed"

from app.schemas import (
    Affiliation, AuthorRecord, CandidateProfile, CoauthorLink, ConflictReport, Evidence, MatchedWork, Policy,
    ProfileAffiliation, ReviewerLoad, RuleCheck, RuleHit, Verdict, stricter,
)


@dataclass
class AuthorContext:
    """What we know about one manuscript author."""
    author_id: str
    name: str
    affiliations: list[Affiliation]
    coauthor_ids: set[str]  # co-authors inside the R1 window (for second-degree checks)
    coauthor_names: dict[str, str] = field(default_factory=dict)


@dataclass
class ManuscriptContext:
    submitted_year: int
    authors: list[AuthorContext]
    unresolved_authors: list[str] = field(default_factory=list)  # names we could not map to a record

    @property
    def author_ids(self) -> set[str]:
        return {a.author_id for a in self.authors}


@dataclass
class CandidateData:
    candidate_id: str
    name: str
    record: AuthorRecord | None
    coauthor_links: list[CoauthorLink] | None
    affiliations: list[Affiliation] | None
    load: ReviewerLoad | None
    sources: list[str]
    suggested_email: str | None = None
    fetch_errors: dict[str, str] = field(default_factory=dict)
    expertise: float = 0.0
    matched_works: list[MatchedWork] = field(default_factory=list)


def _current(affs: list[Affiliation]) -> list[Affiliation]:
    return [a for a in affs if a.end_year is None]


def r5_is_author(c: CandidateData, ms: ManuscriptContext) -> list[RuleHit]:
    if c.candidate_id in ms.author_ids:
        return [RuleHit(rule_id="R5", verdict=Verdict.CONFLICT, message="Candidate is an author of this manuscript",
                        evidence=[Evidence(kind="identity", text=c.name, ref_id=c.candidate_id)])]
    return []


def r1_coauthorship(c: CandidateData, ms: ManuscriptContext, p: Policy) -> list[RuleHit]:
    if not c.coauthor_links:
        return []
    since = ms.submitted_year - p.coauthor_window_years
    names = {a.author_id: a.name for a in ms.authors}
    ev, seen = [], set()
    for link in c.coauthor_links:
        if link.coauthor_id in names and link.year >= since and (link.work_id, link.coauthor_id) not in seen:
            seen.add((link.work_id, link.coauthor_id))
            ev.append(Evidence(kind="paper", text=f"Co-authored with {names[link.coauthor_id]}: \"{link.title}\"",
                               doi=link.doi, year=link.year, ref_id=link.work_id,
                               with_author_id=link.coauthor_id, with_author_name=names[link.coauthor_id]))
    if not ev:
        return []
    return [RuleHit(rule_id="R1", verdict=Verdict.CONFLICT,
                    message=f"Co-authored {len(ev)} paper(s) with a manuscript author since {since}", evidence=ev)]


def r2_same_institution(c: CandidateData, ms: ManuscriptContext) -> list[RuleHit]:
    if not c.affiliations:
        return []
    cand_now = {a.institution_id: a for a in _current(c.affiliations)}
    ev = []
    for au in ms.authors:
        for a in _current(au.affiliations):
            if a.institution_id in cand_now:
                ev.append(Evidence(kind="institution", text=f"Both currently at {a.name} (with {au.name})",
                                   ref_id=a.ror_id or a.institution_id,
                                   with_author_id=au.author_id, with_author_name=au.name))
    if not ev:
        return []
    return [RuleHit(rule_id="R2", verdict=Verdict.CONFLICT, message="Same current institution as a manuscript author",
                    evidence=ev)]


def r3_past_institution(c: CandidateData, ms: ManuscriptContext, p: Policy) -> list[RuleHit]:
    if not c.affiliations or p.institution_window_years == 0:
        return []
    cutoff = ms.submitted_year - p.institution_window_years
    now = ms.submitted_year
    ev = []
    for au in ms.authors:
        for ca in c.affiliations:
            for aa in au.affiliations:
                if ca.institution_id != aa.institution_id:
                    continue
                if ca.end_year is None and aa.end_year is None:
                    continue  # both current -> R2 handles it
                start = max(ca.start_year, aa.start_year)
                end = min(ca.end_year or now, aa.end_year or now)
                if start <= end and end >= cutoff:
                    ev.append(Evidence(kind="institution", year=end,
                                       text=f"Overlapped with {au.name} at {ca.name} ({start}-{end})",
                                       ref_id=ca.ror_id or ca.institution_id,
                                       with_author_id=au.author_id, with_author_name=au.name))
    if not ev:
        return []
    return [RuleHit(rule_id="R3", verdict=Verdict.FLAG,
                    message=f"Shared an institution with a manuscript author since {cutoff}", evidence=ev)]


def r4_second_degree(c: CandidateData, ms: ManuscriptContext, p: Policy) -> list[RuleHit]:
    if not p.second_degree_enabled or not c.coauthor_links:
        return []
    since = ms.submitted_year - p.coauthor_window_years
    cand_co = {l.coauthor_id: l.coauthor_name for l in c.coauthor_links if l.year >= since}
    hits = []
    for au in ms.authors:
        shared = (set(cand_co) & au.coauthor_ids) - ms.author_ids - {c.candidate_id}
        if len(shared) >= p.second_degree_min_shared:
            ev = [Evidence(kind="bridge", text=f"{cand_co[b]} co-authored with both the candidate and {au.name}",
                           ref_id=b, with_author_id=au.author_id, with_author_name=au.name)
                  for b in sorted(shared)]
            hits.append(RuleHit(rule_id="R4", verdict=Verdict.FLAG,
                                message=f"Shares {len(shared)} recent co-authors with {au.name}", evidence=ev))
    return hits


def r6_data_quality(c: CandidateData) -> list[RuleHit]:
    hits = []
    if c.record is None:
        hits.append(RuleHit(rule_id="R6", verdict=Verdict.UNVERIFIED,
                            message="Person not found in the author database; no conflict check was possible",
                            evidence=[Evidence(kind="data", text=f"Unresolved: {c.name} {c.suggested_email or ''}".strip())]))
        return hits
    if c.fetch_errors:
        hits.append(RuleHit(rule_id="R6", verdict=Verdict.UNVERIFIED,
                            message=LOOKUP_FAILED,
                            evidence=[Evidence(kind="data", text=f"{k}: {v[:120]}") for k, v in c.fetch_errors.items()]))
    if c.affiliations is not None and not c.affiliations:
        hits.append(RuleHit(rule_id="R6", verdict=Verdict.UNVERIFIED,
                            message="No affiliation on record; institution conflicts (R2, R3) cannot be checked",
                            evidence=[Evidence(kind="data", text="affiliations: none")]))
    if c.record.same_name_ids and not c.record.orcid:
        hits.append(RuleHit(rule_id="R6", verdict=Verdict.UNVERIFIED,
                            message=f"Identity ambiguous: {len(c.record.same_name_ids)} other record(s) share this name "
                                    f"and there is no ORCID",
                            evidence=[Evidence(kind="identity", text=f"Other record {x}", ref_id=x)
                                      for x in c.record.same_name_ids]))
    return hits


def r7_suggested_email(c: CandidateData, p: Policy) -> list[RuleHit]:
    if "suggested" not in c.sources or not c.suggested_email or c.record is None:
        return []
    domain = c.suggested_email.rsplit("@", 1)[-1].lower()
    profile_domains = {a.email_domain for a in (c.affiliations or []) if a.email_domain and a.end_year is None}
    if c.record.email:
        profile_domains.add(c.record.email.rsplit("@", 1)[-1].lower())
    if domain in {d.lower() for d in p.free_mail_domains}:
        msg = "Author-suggested reviewer was given with a free-mail address"
    elif profile_domains and domain not in profile_domains:
        msg = "Suggested email domain does not match the reviewer's institution"
    else:
        return []
    return [RuleHit(rule_id="R7", verdict=Verdict.FLAG, message=msg + "; verify identity before inviting",
                    evidence=[Evidence(kind="email", text=f"Given: {c.suggested_email}; profile: "
                                                         f"{', '.join(sorted(profile_domains)) or 'none'}")])]


RULE_TITLES = {
    "R1": "Recent co-authorship", "R2": "Same current institution", "R3": "Shared institution within window",
    "R4": "Shared recent co-authors", "R5": "Is a manuscript author", "R6": "Data complete and unambiguous",
    "R7": "Suggested-reviewer email", "R8": "Review load",
}


def build_checks(c: CandidateData, ms: ManuscriptContext, p: Policy, hits: list[RuleHit],
                 overloaded: bool) -> list[RuleCheck]:
    """One row per rule R1-R8: hit (fired), pass (ran, nothing found) or skipped (could not or need not run)."""
    by_rule: dict[str, list[RuleHit]] = {}
    for h in hits:
        by_rule.setdefault(h.rule_id, []).append(h)
    since = ms.submitted_year - p.coauthor_window_years
    no_record = c.record is None
    no_affs = not c.affiliations
    checks: list[RuleCheck] = []

    def add(rule: str, skip_reason: str | None, pass_text: str) -> None:
        if rule in by_rule:
            checks.append(RuleCheck(rule_id=rule, status="hit", summary="; ".join(h.message for h in by_rule[rule])))
        elif skip_reason:
            checks.append(RuleCheck(rule_id=rule, status="skipped", summary=skip_reason))
        else:
            checks.append(RuleCheck(rule_id=rule, status="pass", summary=pass_text))

    not_found = "Skipped: person not found in the author database"
    add("R1", not_found if no_record else ("Skipped: co-author lookup failed" if c.coauthor_links is None else None),
        f"No co-authored papers with a manuscript author since {since}")
    aff_skip = not_found if no_record else (
        "Skipped: affiliation lookup failed" if c.affiliations is None else
        "Skipped: no affiliation on record" if no_affs else None)
    add("R2", aff_skip, "No current institution shared with a manuscript author")
    r3_skip = aff_skip or ("Skipped: disabled by policy (window is 0 years)" if p.institution_window_years == 0 else None)
    add("R3", r3_skip, f"No institution shared with a manuscript author since "
                       f"{ms.submitted_year - p.institution_window_years}")
    r4_skip = not_found if no_record else (
        "Skipped: disabled by policy" if not p.second_degree_enabled else
        "Skipped: co-author lookup failed" if c.coauthor_links is None else None)
    add("R4", r4_skip, f"Shares fewer than {p.second_degree_min_shared} recent co-authors with any manuscript author")
    add("R5", None, "Not an author of this manuscript")
    add("R6", None, "Identity resolved and all lookups returned data")
    r7_skip = ("Skipped: not an author-suggested reviewer" if "suggested" not in c.sources else
               "Skipped: no email given with the suggestion" if not c.suggested_email else
               not_found if no_record else None)
    add("R7", r7_skip, "Suggested email domain matches the reviewer's profile")
    if c.load is None:
        checks.append(RuleCheck(rule_id="R8", status="skipped", summary="Skipped: review load unknown"))
    else:
        txt = f"{c.load.active_reviews} active review(s); limit {p.max_active_reviews}"
        checks.append(RuleCheck(rule_id="R8", status="hit" if overloaded else "pass",
                                summary=("Overloaded: " if overloaded else "") + txt))
    return checks


def build_profile(c: CandidateData) -> CandidateProfile:
    rec = c.record
    domain = rec.email.rsplit("@", 1)[-1].lower() if rec and rec.email and "@" in rec.email else None
    return CandidateProfile(
        orcid=rec.orcid if rec else None, email_domain=domain,
        affiliations=[ProfileAffiliation(name=a.name, email_domain=a.email_domain, start_year=a.start_year,
                                         end_year=a.end_year) for a in (c.affiliations or [])],
        papers_indexed=rec.works_count if rec else None, matched_works=list(c.matched_works))


def evaluate(c: CandidateData, ms: ManuscriptContext, p: Policy) -> ConflictReport:
    hits: list[RuleHit] = []
    hits += r5_is_author(c, ms)
    hits += r6_data_quality(c)
    if c.record is not None:
        hits += r1_coauthorship(c, ms, p)
        hits += r2_same_institution(c, ms)
        hits += r3_past_institution(c, ms, p)
        hits += r4_second_degree(c, ms, p)
        hits += r7_suggested_email(c, p)
    verdict = Verdict.CLEAR
    for h in hits:
        verdict = stricter(verdict, h.verdict)
    # An unidentified manuscript author means conflicts with them are unchecked. That is stricter than a FLAG
    # (which may be an understated CONFLICT with that author), so it lifts both CLEAR and FLAG to UNVERIFIED.
    if ms.unresolved_authors and verdict in (Verdict.CLEAR, Verdict.FLAG):
        hits.append(RuleHit(rule_id="R6", verdict=Verdict.UNVERIFIED,
                            message="A manuscript author could not be identified, so conflicts with them are unchecked",
                            evidence=[Evidence(kind="data", text=f"Unresolved author: {n}") for n in ms.unresolved_authors]))
        verdict = Verdict.UNVERIFIED
    overloaded = bool(c.load and c.load.active_reviews >= p.max_active_reviews)  # R8
    return ConflictReport(candidate_id=c.candidate_id, candidate_name=c.name, verdict=verdict, hits=hits,
                          overloaded=overloaded, active_reviews=c.load.active_reviews if c.load else None,
                          sources=c.sources, expertise=c.expertise,
                          checks=build_checks(c, ms, p, hits, overloaded), profile=build_profile(c))
