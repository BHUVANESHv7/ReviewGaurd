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
# Possible-competitor badge (and R9 when policy.competitor_check.as_verdict): neutral wording on purpose.
COMPETITOR_TEXT = "Recent work closely overlaps this manuscript: possible competitor. Editor to judge."

from app.schemas import (
    Affiliation, AuthorRecord, CandidateProfile, CoauthorLink, ConflictReport, Evidence, LinkedRecord, MatchedWork,
    Policy, ProfileAffiliation, ReviewerLoad, RuleCheck, RuleHit, SimilarPaper, Verdict, stricter,
)


@dataclass
class AuthorContext:
    """What we know about one manuscript author."""
    author_id: str
    name: str
    affiliations: list[Affiliation]
    coauthor_ids: set[str]  # co-authors inside the R1 window (for second-degree checks)
    coauthor_names: dict[str, str] = field(default_factory=dict)
    coauthor_clusters: dict[str, str] = field(default_factory=dict)  # co-author record -> same-person cluster
    # Set for another record linked to a manuscript author (record linkage): whose record it is, and the link.
    via_id: str | None = None
    via_name: str | None = None
    link: LinkedRecord | None = None

    @property
    def owner_id(self) -> str:
        return self.via_id or self.author_id

    @property
    def owner_name(self) -> str:
        return self.via_name or self.name


@dataclass
class ManuscriptContext:
    submitted_year: int
    authors: list[AuthorContext]
    unresolved_authors: list[str] = field(default_factory=list)  # names we could not map to a record
    other_author_ids: set[str] = field(default_factory=set)  # records of authors not in `authors` (for R4)

    @property
    def author_ids(self) -> set[str]:
        return {a.author_id for a in self.authors}

    @property
    def exclude_ids(self) -> set[str]:
        return self.author_ids | self.other_author_ids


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
    linked: list["LinkedCandidate"] = field(default_factory=list)  # other records linked to the candidate
    # Recent papers very similar to the manuscript (policy.competitor_check). None = not looked up / failed.
    competitor_papers: list[SimilarPaper] | None = None


@dataclass
class LinkedCandidate:
    """Another record that is probably the candidate, with its own co-authors and affiliations."""
    link: LinkedRecord
    coauthor_links: list[CoauthorLink]
    affiliations: list[Affiliation]


def _current(affs: list[Affiliation]) -> list[Affiliation]:
    return [a for a in affs if a.end_year is None]


def r5_is_author(c: CandidateData, ms: ManuscriptContext) -> list[RuleHit]:
    if c.candidate_id in ms.author_ids:
        au = next(a for a in ms.authors if a.author_id == c.candidate_id)
        return [RuleHit(rule_id="R5", verdict=Verdict.CONFLICT, message="Candidate is an author of this manuscript",
                        evidence=[Evidence(kind="identity", text=c.name, ref_id=c.candidate_id,
                                           with_author_id=au.owner_id, with_author_name=au.owner_name)])]
    return []


def r1_coauthorship(c: CandidateData, ms: ManuscriptContext, p: Policy) -> list[RuleHit]:
    if not c.coauthor_links:
        return []
    since = ms.submitted_year - p.coauthor_window_years
    by_id = {a.author_id: a for a in ms.authors}
    ev, seen = [], set()
    for link in c.coauthor_links:
        if link.coauthor_id in by_id and link.year >= since and (link.work_id, link.coauthor_id) not in seen:
            seen.add((link.work_id, link.coauthor_id))
            au = by_id[link.coauthor_id]
            ev.append(Evidence(kind="paper", text=f"Co-authored with {au.name}: \"{link.title}\"",
                               doi=link.doi, year=link.year, ref_id=link.work_id,
                               with_author_id=au.owner_id, with_author_name=au.owner_name))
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
                                   with_author_id=au.owner_id, with_author_name=au.owner_name))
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
                                       with_author_id=au.owner_id, with_author_name=au.owner_name))
    if not ev:
        return []
    return [RuleHit(rule_id="R3", verdict=Verdict.FLAG,
                    message=f"Shared an institution with a manuscript author since {cutoff}", evidence=ev)]


def r4_second_degree(c: CandidateData, ms: ManuscriptContext, p: Policy) -> list[RuleHit]:
    if not p.second_degree_enabled or not c.coauthor_links:
        return []
    since = ms.submitted_year - p.coauthor_window_years
    # Co-authors are compared by same-person cluster (record linkage), so a bridge with two records counts once.
    # Without linkage every record is its own cluster and this is a plain comparison of record ids.
    cluster: dict[str, str] = {}
    for au in ms.authors:
        cluster.update(au.coauthor_clusters)
    cand_co: dict[str, tuple[str, str]] = {}  # cluster -> (record id, name)
    for l in c.coauthor_links:
        if l.year >= since:
            if l.coauthor_cluster:
                cluster[l.coauthor_id] = l.coauthor_cluster
            cand_co.setdefault(l.coauthor_cluster or l.coauthor_id, (l.coauthor_id, l.coauthor_name))
    excluded = {cluster.get(x, x) for x in ms.exclude_ids | {c.candidate_id}}
    hits = []
    for au in ms.authors:
        shared = (set(cand_co) & {cluster.get(x, x) for x in au.coauthor_ids}) - excluded
        if len(shared) >= p.second_degree_min_shared:
            ev = [Evidence(kind="bridge", text=f"{cand_co[b][1]} co-authored with both the candidate and {au.name}",
                           ref_id=cand_co[b][0], with_author_id=au.owner_id, with_author_name=au.owner_name)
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
    "R7": "Suggested-reviewer email", "R8": "Review load", "R9": "Possible competitor",
}


def competitor_evidence(c: CandidateData, p: Policy) -> tuple[bool | None, list[Evidence]]:
    """(badge, evidence) for the possible-competitor check. None = not checked (disabled, or the lookup failed).
    The papers come already filtered by the policy (window and similarity); the badge needs min_papers of them."""
    cc = p.competitor_check
    if not cc.enabled or c.record is None or c.competitor_papers is None:
        return None, []
    ev = [Evidence(kind="paper", text=f"\"{x.title}\" ({x.year}), similarity {x.similarity:.2f}", doi=x.doi,
                   year=x.year, ref_id=x.work_id, similarity=x.similarity) for x in c.competitor_papers]
    badge = len(ev) >= cc.min_papers
    return badge, (ev if badge else [])


def r9_competitor(c: CandidateData, p: Policy) -> list[RuleHit]:
    """Only when policy.competitor_check.as_verdict: the possible-competitor badge also raises a FLAG."""
    if not (p.competitor_check.enabled and p.competitor_check.as_verdict):
        return []
    badge, ev = competitor_evidence(c, p)
    return [RuleHit(rule_id="R9", verdict=Verdict.FLAG, message=COMPETITOR_TEXT, evidence=ev)] if badge else []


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
    cc = p.competitor_check
    if cc.enabled and cc.as_verdict:  # R9 is a rule only when the policy makes it one
        add("R9", not_found if no_record else (
            "Skipped: similar-paper lookup failed" if c.competitor_papers is None else None),
            f"Fewer than {cc.min_papers} papers from the last {cc.window_years} years with similarity "
            f">= {cc.min_similarity:.2f} to this manuscript")
    return checks


def build_profile(c: CandidateData) -> CandidateProfile:
    rec = c.record
    domain = rec.email.rsplit("@", 1)[-1].lower() if rec and rec.email and "@" in rec.email else None
    return CandidateProfile(
        orcid=rec.orcid if rec else None, email_domain=domain,
        affiliations=[ProfileAffiliation(name=a.name, email_domain=a.email_domain, start_year=a.start_year,
                                         end_year=a.end_year) for a in (c.affiliations or [])],
        papers_indexed=rec.works_count if rec else None, matched_works=list(c.matched_works))


def _relation_hits(c: CandidateData, ms: ManuscriptContext, p: Policy) -> list[RuleHit]:
    """R5 and R1-R4: the rules that relate the candidate to a manuscript author."""
    hits = r5_is_author(c, ms)
    if c.record is not None:
        hits += r1_coauthorship(c, ms, p)
        hits += r2_same_institution(c, ms)
        hits += r3_past_institution(c, ms, p)
        hits += r4_second_degree(c, ms, p)
    return hits


def _ev_key(rule_id: str, e: Evidence) -> tuple:
    return rule_id, e.kind, e.ref_id, e.with_author_id, e.year


def linked_message(original: RuleHit, verdict: Verdict, ids: str, strength: str) -> str:
    if strength == "possible":
        return f"Possible conflict via possibly linked record {ids}: {original.message}"
    if original.verdict == Verdict.CONFLICT and verdict != Verdict.CONFLICT:
        return f"Likely conflict via linked record {ids}: {original.message}"
    return f"Via linked record {ids} (same person): {original.message}"


def linked_hits(c: CandidateData, ms: ManuscriptContext, p: Policy, direct: list[RuleHit]) -> list[RuleHit]:
    """Hits that appear only when another record of the candidate or of an author is included (record linkage).

    A 'same person' link gives the hit's own verdict when policy.linked_record_verdict is CONFLICT, otherwise
    at most UNVERIFIED ("likely conflict via linked record ..."). A 'possible' link always gives at most
    UNVERIFIED. Each hit carries its own evidence plus the evidence for the link."""
    if c.record is None or (not c.linked and all(a.via_id is None for a in ms.authors)):
        return []
    seen = {_ev_key(h.rule_id, e) for h in direct for e in h.evidence}
    views: list[tuple[CandidateData, LinkedRecord | None]] = [(c, None)]
    for lc in c.linked:
        views.append((CandidateData(candidate_id=lc.link.author_id, name=lc.link.name,
                                    record=AuthorRecord(author_id=lc.link.author_id, name=lc.link.name),
                                    coauthor_links=lc.coauthor_links, affiliations=lc.affiliations, load=None,
                                    sources=[]), lc.link))
    out: list[RuleHit] = []
    for view, clink in views:
        for au in ms.authors:
            if clink is None and au.via_id is None:
                continue  # the direct pair: already evaluated
            sub = ManuscriptContext(submitted_year=ms.submitted_year, authors=[au], other_author_ids=ms.exclude_ids)
            for h in _relation_hits(view, sub, p):
                fresh = [e for e in h.evidence if _ev_key(h.rule_id, e) not in seen]
                if not fresh:
                    continue
                seen.update(_ev_key(h.rule_id, e) for e in fresh)
                used = [(l, whose) for l, whose in ((clink, c.name), (au.link, au.owner_name)) if l is not None]
                strength = "possible" if any(l.strength == "possible" for l, _ in used) else "same_person"
                verdict = h.verdict
                if strength == "possible" or p.linked_record_verdict == "UNVERIFIED":
                    verdict = Verdict.UNVERIFIED if h.verdict == Verdict.CONFLICT else h.verdict
                ids = ", ".join(l.author_id for l, _ in used)
                link_ev = [Evidence(kind="identity", ref_id=l.author_id,
                                    text=f"Record {l.author_id} ({l.name}) is linked to {whose} as "
                                         + ("the same person" if l.strength == "same_person"
                                            else "possibly the same person") + f": {l.reason}")
                           for l, whose in used]
                out.append(RuleHit(rule_id=h.rule_id, verdict=verdict,
                                   message=linked_message(h, verdict, ids, strength), evidence=fresh + link_ev))
    return out


def evaluate(c: CandidateData, ms: ManuscriptContext, p: Policy) -> ConflictReport:
    direct_ms = ManuscriptContext(submitted_year=ms.submitted_year,
                                  authors=[a for a in ms.authors if a.via_id is None],
                                  unresolved_authors=ms.unresolved_authors, other_author_ids=ms.exclude_ids)
    hits: list[RuleHit] = []
    hits += r5_is_author(c, direct_ms)
    hits += r6_data_quality(c)
    if c.record is not None:
        hits += r1_coauthorship(c, direct_ms, p)
        hits += r2_same_institution(c, direct_ms)
        hits += r3_past_institution(c, direct_ms, p)
        hits += r4_second_degree(c, direct_ms, p)
        hits += linked_hits(c, ms, p, hits)
        hits += r7_suggested_email(c, p)
        hits += r9_competitor(c, p)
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
    competitor, comp_ev = competitor_evidence(c, p)  # badge (like R8), a verdict only via R9 above
    return ConflictReport(candidate_id=c.candidate_id, candidate_name=c.name, verdict=verdict, hits=hits,
                          overloaded=overloaded, active_reviews=c.load.active_reviews if c.load else None,
                          sources=c.sources, expertise=c.expertise,
                          checks=build_checks(c, ms, p, hits, overloaded), profile=build_profile(c),
                          competitor=competitor, competitor_papers=comp_ev)
