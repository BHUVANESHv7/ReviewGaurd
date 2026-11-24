"""Agent 4 - Invitation Ranker: order usable candidates and explain each choice.

Score = w_e * expertise + w_a * availability, availability = 1 - active/max.
Only CLEAR, non-overloaded candidates are ranked. The LLM writes the one-line
reasons; it cannot add, remove or reorder candidates (we ignore unknown ids
and fill any missing reason from a template).
"""
from __future__ import annotations

import json
import re

from app.agents import topic_extractor
from app.agents.base import RunContext
from app.expertise import coverage as expertise_coverage
from app.expertise import panel as panel_optimizer
from app.mcp_client import ToolError, ToolUnavailable
from app.privacy import manuscript_identities
from app.schemas import (
    Candidate, ComponentScoresResult, ConflictReport, ManuscriptTopics, RankedInvitation, RankerReasons, Verdict,
)

SYSTEM = """You are the Invitation Ranker in a reviewer-matching system. For each candidate, write ONE short,
factual sentence (max 30 words) telling a journal editor why this person is a good reviewer for the
manuscript, citing their most relevant paper title and their current review load. Do not invent facts.
Refer to each person by name or as "they"; never use gendered pronouns (he, she, his, her), since gender is
not known. Return reasons keyed by candidate id."""


GENDERED = re.compile(r"\b(he|she|him|his|her|hers|himself|herself)\b", re.I)


def _template_reason(c: Candidate, r: ConflictReport) -> str:
    if c.matched_works:
        w = c.matched_works[0]
        paper = f"published \"{w.title}\" ({w.year})"
    else:
        paper = "has a closely matching publication record"
    load = f"{r.active_reviews} active review(s)" if r.active_reviews is not None else "unknown review load"
    return f"Strong topical match: {paper}; {load}; no conflicts found."


def categorize(reports: dict[str, ConflictReport]) -> dict[str, list[str]]:
    out = {"needs_judgment": [], "unverified": [], "conflicts": [], "overloaded": []}
    for cid, r in reports.items():
        if r.verdict == Verdict.CONFLICT:
            out["conflicts"].append(cid)
        elif r.verdict == Verdict.UNVERIFIED:
            out["unverified"].append(cid)
        elif r.verdict == Verdict.FLAG:
            out["needs_judgment"].append(cid)
        elif r.overloaded:
            out["overloaded"].append(cid)
    return out


async def run(ctx: RunContext, manuscript: dict, candidates: dict[str, Candidate],
              reports: dict[str, ConflictReport],
              author_affiliations: list[str] | None = None) -> tuple[list[RankedInvitation], str]:
    p = ctx.policy
    usable = [cid for cid, r in reports.items() if r.verdict == Verdict.CLEAR and not r.overloaded]
    scored = []
    for cid in usable:
        r = reports[cid]
        avail = max(0.0, 1.0 - (r.active_reviews or 0) / p.max_active_reviews)
        score = p.weight_expertise * r.expertise + p.weight_availability * avail
        scored.append((round(score, 4), cid, avail))
    scored.sort(key=lambda t: (-t[0], t[1]))
    top = scored[: p.shortlist_size]
    if not top:
        return [], "none"
    # With redaction on, candidate names go out as "Reviewer 1", "Reviewer 2"... and are put back afterwards.
    redact = ctx.policy.llm_privacy.redact_identities
    alias = {cid: (f"Reviewer {i}" if redact else candidates[cid].name) for i, (_, cid, _) in enumerate(top, start=1)}
    payload = [{"id": cid, "name": alias[cid],
                "best_papers": [f"{w.title} ({w.year})" for w in candidates[cid].matched_works[:2]],
                "active_reviews": reports[cid].active_reviews} for _, cid, _ in top]
    fields = {"title": manuscript["title"], "candidates": json.dumps(payload, indent=1)}
    identities = manuscript_identities(manuscript, (author_affiliations or [])
                                       + ([candidates[cid].name for _, cid, _ in top] if redact else []))
    fallback = lambda: RankerReasons(reasons={cid: _template_reason(candidates[cid], reports[cid])  # noqa: E731
                                              for _, cid, _ in top})
    reasons, provider = await ctx.llm.complete_json("invitation_ranker", SYSTEM, fields, RankerReasons, fallback,
                                                    identities=identities)
    ranked = []
    for i, (score, cid, avail) in enumerate(top, start=1):
        reason = reasons.reasons.get(cid)
        if reason and redact:
            reason = re.sub(rf"\b{re.escape(alias[cid])}\b", candidates[cid].name, reason)
        if not reason or GENDERED.search(reason):  # gender is unknown: never let a guessed pronoun into an email
            reason = _template_reason(candidates[cid], reports[cid])
        ranked.append(RankedInvitation(author_id=cid, name=candidates[cid].name, rank=i, score=score,
                                       expertise=reports[cid].expertise, availability=round(avail, 3), reason=reason))
    return ranked, provider


async def expertise_panel(ctx: RunContext, manuscript: dict, topics: ManuscriptTopics,
                          candidates: dict[str, Candidate], reports: dict[str, ConflictReport]) -> dict:
    """Research expertise coverage for this manuscript: components x candidates matrix with publication evidence,
    and a complementary panel (app/expertise). Eligibility comes from the conflict reports; a failed lookup only
    leaves the section empty with the reason, it never affects the shortlist or a verdict."""
    components = topic_extractor.components_for(manuscript, topics)
    names = {cid: c.name for cid, c in candidates.items()}
    scorable = [cid for cid in reports if not cid.startswith("unresolved:")][:200]
    scores = None
    if components and scorable:
        try:
            scores = await ctx.toolbox.call("score_components", {"components": [c.name for c in components],
                                                                 "author_ids": scorable},
                                            ComponentScoresResult, agent="invitation_ranker")
        except (ToolError, ToolUnavailable) as e:
            ctx.tracer.emit("warning", "invitation_ranker", message=f"Expertise coverage unavailable: {e.message}")
            return {"error": f"Expertise scores could not be computed: {e.message}",
                    "components": [c.model_dump() for c in components]}
    cov = expertise_coverage.build(components, scores, reports, names, ctx.policy)
    cov["panel"] = panel_optimizer.select(cov, ctx.policy)
    ctx.tracer.emit("expertise_panel", "invitation_ranker", components=[c.name for c in components],
                    panel=[m["author_id"] for m in cov["panel"]["members"]],
                    covered=cov["panel"]["covered"], total=cov["panel"]["total"],
                    uncovered=[u["component"] for u in cov["panel"]["uncovered"]])
    return cov
