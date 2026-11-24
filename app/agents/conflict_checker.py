"""Agent 3 - Conflict Checker: gather evidence via MCP, apply rules, in parallel.

* Manuscript authors are resolved once per run (ORCID -> email -> name).
* Each candidate is vetted concurrently (bounded by policy.vetting_concurrency);
  its four lookups also run concurrently.
* A failed lookup becomes UNVERIFIED for that candidate (R6), never CLEAR.
* Workload lookup failing only means "load unknown": it cannot hide a conflict.
"""
from __future__ import annotations

import asyncio

from app.agents.base import RunContext
from app.conflict.rules import (
    LOOKUP_FAILED, AuthorContext, CandidateData, LinkedCandidate, ManuscriptContext, evaluate,
)
from app.mcp_client import ToolError, ToolUnavailable
from app.schemas import (
    AffiliationsResult, AuthorRecord, Candidate, CoauthorsResult, ConflictReport, FindAuthorsResult, LinkedRecord,
    LinkedRecordsResult, RecentSimilarPapersResult, ReviewerLoad, SimilarPaper, Verdict, stricter,
)


async def _author_context(ctx: RunContext, author_id: str, name: str, since: int,
                          via: AuthorContext | None = None, link: LinkedRecord | None = None) -> AuthorContext:
    affs, cos = await asyncio.gather(
        ctx.toolbox.call("get_affiliations", {"author_id": author_id}, AffiliationsResult, agent="conflict_checker"),
        ctx.toolbox.call("get_coauthors", {"author_id": author_id, "since_year": since}, CoauthorsResult,
                         agent="conflict_checker"))
    return AuthorContext(author_id=author_id, name=name, affiliations=affs.affiliations,
                         coauthor_ids={l.coauthor_id for l in cos.links},
                         coauthor_names={l.coauthor_id: l.coauthor_name for l in cos.links},
                         coauthor_clusters={l.coauthor_id: l.coauthor_cluster for l in cos.links
                                            if l.coauthor_cluster},
                         via_id=via.author_id if via else None, via_name=via.name if via else None, link=link)


async def _linked_author_records(ctx: RunContext, authors: list[AuthorContext], since: int,
                                 warnings: list[str]) -> list[AuthorContext]:
    """Other records linked to the identified authors (record linkage), so conflicts on them are seen too."""
    known = {a.author_id for a in authors}
    out: list[AuthorContext] = []
    for a in list(authors):
        try:
            res = await ctx.toolbox.call("get_linked_records", {"author_id": a.author_id}, LinkedRecordsResult,
                                         agent="conflict_checker")
        except (ToolError, ToolUnavailable) as e:
            warnings.append(f"Linked records of manuscript author '{a.name}' could not be looked up "
                            f"({e.message}); conflicts through another record of this author are unchecked")
            continue
        for link in res.links:
            if link.author_id in known:
                continue
            known.add(link.author_id)
            out.append(await _author_context(ctx, link.author_id, link.name, since, via=a, link=link))
            warnings.append(f"Manuscript author '{a.name}' has another record {link.author_id} ({link.name}), "
                            f"linked as {link.strength.replace('_', ' ')}: {link.reason}")
    return out


async def _identify_by_name_variant(ctx: RunContext, a: dict, known: list[AuthorContext]) -> tuple[object, str]:
    """Second chance for an author no exact lookup found: a record with a different form of the name
    ("M. Okafor" for "Maya Okafor"), accepted only if it is the only one and something independent confirms it:
    it co-authored with another identified author of this manuscript, or the given email's domain is one of its
    institutions. A wrong identification would hide that author's conflicts, so anything less stays unidentified.
    Returns (record or None, explanation)."""
    if not a.get("name"):
        return None, ""
    found = await ctx.toolbox.call("find_name_variants", {"name": a["name"]}, FindAuthorsResult,
                                   agent="conflict_checker")
    ids = {k.author_id for k in known}
    cands = [m for m in found.matches if m.author_id not in ids]
    if not cands:
        return None, ""
    if len(cands) > 1:
        return None, f"{len(cands)} records have a compatible name form, so none was used"
    m = cands[0]
    links = await ctx.toolbox.call("get_coauthors", {"author_id": m.author_id, "since_year": 1900}, CoauthorsResult,
                                   agent="conflict_checker")
    linked = {l.coauthor_id for l in links.links}
    shared = [k for k in known if k.author_id in linked]
    if shared:
        return m, f"co-authorship with {shared[0].name}"
    if a.get("email") and "@" in a["email"]:
        domain = a["email"].rsplit("@", 1)[-1].lower()
        affs = await ctx.toolbox.call("get_affiliations", {"author_id": m.author_id}, AffiliationsResult,
                                      agent="conflict_checker")
        domains = {x.email_domain.lower() for x in affs.affiliations if x.email_domain}
        if m.email and "@" in m.email:
            domains.add(m.email.rsplit("@", 1)[-1].lower())
        if domain in domains:
            return m, f"the email domain {domain}"
    return None, f"record {m.author_id} ({m.name}) has a compatible name form but nothing confirmed it"


async def resolve_manuscript_authors(ctx: RunContext, manuscript: dict) -> tuple[ManuscriptContext, list[str]]:
    year = manuscript["submitted_year"]
    since = year - ctx.policy.coauthor_window_years
    authors: list[AuthorContext] = []
    unresolved: list[str] = []
    warnings: list[str] = []
    pending: list[dict] = []
    for a in manuscript["authors"]:
        found = None
        for key in ("orcid", "email", "name"):
            if a.get(key):
                r = await ctx.toolbox.call("find_authors", {key: a[key]}, FindAuthorsResult, agent="conflict_checker")
                if r.matches:
                    found = r
                    break
        if not found:
            pending.append(a)
            continue
        if len(found.matches) > 1:
            warnings.append(f"Manuscript author '{a['name']}' matches {len(found.matches)} records by "
                            f"{found.matched_on}; checking conflicts against all of them")
        for m in found.matches:
            authors.append(await _author_context(ctx, m.author_id, m.name, since))
    for a in pending:  # after the exact pass, so other identified authors can confirm a name-form match
        m, why = (await _identify_by_name_variant(ctx, a, authors)
                  if ctx.policy.identify_authors_by_name_form else (None, ""))
        if m is None:
            unresolved.append(a["name"])
            warnings.append(f"Manuscript author '{a['name']}' not found in the author database"
                            + (f" ({why})" if why else ""))
            continue
        warnings.append(f"Manuscript author '{a['name']}' identified as {m.name} ({m.author_id}) from a different "
                        f"form of the name, confirmed by {why}")
        authors.append(await _author_context(ctx, m.author_id, m.name, since))
    authors += await _linked_author_records(ctx, authors, since, warnings)
    for w in warnings:
        ctx.tracer.emit("warning", "conflict_checker", message=w)
    return ManuscriptContext(submitted_year=year, authors=authors, unresolved_authors=unresolved), warnings


async def _gather_candidate(ctx: RunContext, c: Candidate, since: int) -> CandidateData:
    data = CandidateData(candidate_id=c.author_id, name=c.name, record=None, coauthor_links=None, affiliations=None,
                         load=None, sources=list(c.sources), suggested_email=c.suggested_email, expertise=c.expertise,
                         matched_works=list(c.matched_works))
    if c.author_id.startswith("unresolved:"):
        return data
    tb = ctx.toolbox
    calls = {
        "record": tb.call("get_author", {"author_id": c.author_id}, AuthorRecord, agent="conflict_checker"),
        "coauthors": tb.call("get_coauthors", {"author_id": c.author_id, "since_year": since}, CoauthorsResult,
                             agent="conflict_checker"),
        "affiliations": tb.call("get_affiliations", {"author_id": c.author_id}, AffiliationsResult,
                                agent="conflict_checker"),
        "load": tb.call("get_reviewer_load", {"author_id": c.author_id}, ReviewerLoad, agent="conflict_checker"),
        "linked": tb.call("get_linked_records", {"author_id": c.author_id}, LinkedRecordsResult,
                          agent="conflict_checker"),
    }
    results = await asyncio.gather(*calls.values(), return_exceptions=True)
    for key, res in zip(calls, results):
        if isinstance(res, BaseException):
            if not isinstance(res, (ToolError, ToolUnavailable)):
                raise res
            if key == "load":
                ctx.tracer.emit("warning", "conflict_checker", message=f"Load unknown for {c.name}: {res.message}")
            elif key == "record":
                # We know the id exists (it came from search); keep a minimal record so other rules still run.
                data.record = AuthorRecord(author_id=c.author_id, name=c.name)
                data.fetch_errors[key] = res.message
            else:
                data.fetch_errors[key] = res.message
            continue
        if key == "record":
            data.record = res
        elif key == "coauthors":
            data.coauthor_links = res.links
        elif key == "affiliations":
            data.affiliations = res.affiliations
        elif key == "load":
            data.load = res
        elif key == "linked":
            try:
                data.linked = await _gather_linked(ctx, res.links, since)
            except (ToolError, ToolUnavailable) as e:
                data.fetch_errors["linked"] = e.message
    return data


async def _gather_linked(ctx: RunContext, links: list[LinkedRecord], since: int) -> list[LinkedCandidate]:
    """Co-authors and affiliations of each record linked to the candidate."""
    async def one(link: LinkedRecord) -> LinkedCandidate:
        cos, affs = await asyncio.gather(
            ctx.toolbox.call("get_coauthors", {"author_id": link.author_id, "since_year": since}, CoauthorsResult,
                             agent="conflict_checker"),
            ctx.toolbox.call("get_affiliations", {"author_id": link.author_id}, AffiliationsResult,
                             agent="conflict_checker"))
        return LinkedCandidate(link=link, coauthor_links=cos.links, affiliations=affs.affiliations)
    return list(await asyncio.gather(*(one(l) for l in links)))


async def competitor_lookup(ctx: RunContext, author_ids: list[str], query: str | None,
                            submitted_year: int) -> tuple[dict[str, list[SimilarPaper]] | None, str]:
    """Recent papers very similar to the manuscript, per candidate (policy.competitor_check), in one call.
    Returns (None, reason) when the check is off or the lookup failed."""
    cc = ctx.policy.competitor_check
    ids = [a for a in author_ids if not a.startswith("unresolved:")]
    if not cc.enabled or not query or not ids:
        return None, "disabled"
    try:
        res = await ctx.toolbox.call("get_recent_similar_papers", {
            "author_ids": ids, "query": query[:8000], "since_year": submitted_year - cc.window_years,
            "min_similarity": cc.min_similarity}, RecentSimilarPapersResult, agent="conflict_checker")
    except (ToolError, ToolUnavailable) as e:
        ctx.tracer.emit("warning", "conflict_checker", message=f"Possible-competitor check unavailable: {e.message}")
        return None, e.message
    return {a.author_id: a.papers for a in res.authors}, ""


def _apply_competitor(ctx: RunContext, data: CandidateData, found: dict | None, why: str) -> None:
    if found is not None:
        data.competitor_papers = found.get(data.candidate_id, [])
    elif why != "disabled" and ctx.policy.competitor_check.as_verdict:
        data.fetch_errors["competitor"] = why  # a rule that could not run: UNVERIFIED, never a silent pass


async def recheck(ctx: RunContext, ms: ManuscriptContext, c: Candidate, query: str | None = None) -> ConflictReport:
    """Vet one candidate again on current data. Stores nothing: the run's own reports stay as they were."""
    since = ms.submitted_year - ctx.policy.coauthor_window_years
    data = await _gather_candidate(ctx, c, since)
    if data.record is not None:
        found, why = await competitor_lookup(ctx, [c.author_id], query, ms.submitted_year)
        _apply_competitor(ctx, data, found, why)
    return evaluate(data, ms, ctx.policy)


def lookup_failed(report: dict | ConflictReport) -> bool:
    return _lookup_failed(report)


def _lookup_failed(report: dict | ConflictReport) -> bool:
    r = report if isinstance(report, ConflictReport) else ConflictReport.model_validate(report)
    return any(h.rule_id == "R6" and h.message == LOOKUP_FAILED for h in r.hits)


def merge_reports(old: ConflictReport | None, new: ConflictReport, tracer=None) -> ConflictReport:
    """Combine a re-vet with an earlier report of the same candidate.

    * The re-vet ran cleanly (no failed lookups): it supersedes an old report that was
      UNVERIFIED only because a lookup failed (safe reprocessing).
    * Otherwise the two disagree on incomplete data: the stricter verdict wins, and we log it.
    """
    if old is None:
        return new
    if not _lookup_failed(new) and _lookup_failed(old):
        if tracer:
            tracer.emit("revetted", "conflict_checker", candidate=new.candidate_id,
                        before=old.verdict.value, after=new.verdict.value)
        return new
    if old.verdict == new.verdict:
        return new
    winner = new if stricter(old.verdict, new.verdict) == new.verdict else old
    if tracer:
        tracer.emit("conflict_resolved", "conflict_checker", candidate=new.candidate_id,
                    verdicts=[old.verdict.value, new.verdict.value], kept=winner.verdict.value,
                    rule="stricter verdict wins")
    return winner


async def run(ctx: RunContext, ms: ManuscriptContext, candidates: list[Candidate],
              already: dict[str, dict], query: str | None = None) -> dict[str, ConflictReport]:
    """Vet new candidates, and re-vet earlier ones whose lookups failed (retry on the next round).
    `query` is the manuscript text, for the possible-competitor check (skipped without it)."""
    since = ms.submitted_year - ctx.policy.coauthor_window_years
    sem = asyncio.Semaphore(ctx.policy.vetting_concurrency)
    reports: dict[str, ConflictReport] = {}
    found: dict | None = None
    why = "disabled"

    async def vet(c: Candidate) -> None:
        async with sem:
            data = await _gather_candidate(ctx, c, since)
            if data.record is not None:
                _apply_competitor(ctx, data, found, why)
            rep = evaluate(data, ms, ctx.policy)
            if rep.competitor:
                ctx.store.audit("system", "competitor_badge", {
                    "run_id": ctx.run_id, "candidate": c.author_id, "name": c.name, "verdict": rep.verdict.value,
                    "as_verdict": ctx.policy.competitor_check.as_verdict,
                    "papers": [{"work_id": e.ref_id, "title": e.text, "year": e.year, "doi": e.doi,
                                "similarity": e.similarity} for e in rep.competitor_papers]})
            prev = ConflictReport.model_validate(already[c.author_id]) if c.author_id in already else None
            rep = merge_reports(prev, rep, ctx.tracer)
            reports[c.author_id] = rep
            ctx.store.execute("INSERT OR REPLACE INTO conflict_reports VALUES (?,?,?,?)",
                              (ctx.run_id, c.author_id, rep.verdict.value, rep.model_dump_json()))
            current = [a.name for a in (rep.profile.affiliations if rep.profile else []) if a.end_year is None]
            ctx.tracer.emit("candidate_vetted", "conflict_checker", candidate=c.author_id, name=c.name,
                            verdict=rep.verdict.value, rules=[h.rule_id for h in rep.hits],
                            overloaded=rep.overloaded, institution=current[0] if current else None,
                            active_reviews=rep.active_reviews, competitor=rep.competitor)

    todo = [c for c in candidates if c.author_id not in already or _lookup_failed(already[c.author_id])]
    found, why = await competitor_lookup(ctx, [c.author_id for c in todo], query, ms.submitted_year)
    await asyncio.gather(*(vet(c) for c in todo))
    return reports


def count_usable(reports: dict[str, dict]) -> int:
    return sum(1 for r in reports.values() if r["verdict"] == Verdict.CLEAR.value and not r["overloaded"])
