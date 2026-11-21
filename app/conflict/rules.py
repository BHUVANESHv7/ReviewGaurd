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
    Affiliation, AuthorRecord, CoauthorLink, ConflictReport, Evidence, Policy, ReviewerLoad, RuleHit, Verdict,
    stricter,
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
                               doi=link.doi, year=link.year, ref_id=link.work_id))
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
                                   ref_id=a.ror_id or a.institution_id))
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
                                       ref_id=ca.ror_id or ca.institution_id))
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
                           ref_id=b) for b in sorted(shared)]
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
    if ms.unresolved_authors and verdict == Verdict.CLEAR:
        hits.append(RuleHit(rule_id="R6", verdict=Verdict.UNVERIFIED,
                            message="A manuscript author could not be identified, so conflicts with them are unchecked",
                            evidence=[Evidence(kind="data", text=f"Unresolved author: {n}") for n in ms.unresolved_authors]))
        verdict = Verdict.UNVERIFIED
    overloaded = bool(c.load and c.load.active_reviews >= p.max_active_reviews)  # R8
    return ConflictReport(candidate_id=c.candidate_id, candidate_name=c.name, verdict=verdict, hits=hits,
                          overloaded=overloaded, active_reviews=c.load.active_reviews if c.load else None,
                          sources=c.sources, expertise=c.expertise)
