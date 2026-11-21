"""Agent 4 - Invitation Ranker: order usable candidates and explain each choice.

Score = w_e * expertise + w_a * availability, availability = 1 - active/max.
Only CLEAR, non-overloaded candidates are ranked. The LLM writes the one-line
reasons; it cannot add, remove or reorder candidates (we ignore unknown ids
and fill any missing reason from a template).
"""
from __future__ import annotations

import json

from app.agents.base import RunContext
from app.schemas import Candidate, ConflictReport, RankedInvitation, RankerReasons, Verdict

SYSTEM = """You are the Invitation Ranker in a reviewer-matching system. For each candidate, write ONE short,
factual sentence (max 30 words) telling a journal editor why this person is a good reviewer for the
manuscript, citing their most relevant paper title and their current review load. Do not invent facts.
Return reasons keyed by candidate id."""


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
              reports: dict[str, ConflictReport]) -> tuple[list[RankedInvitation], str]:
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
    payload = [{"id": cid, "name": candidates[cid].name,
                "best_papers": [f"{w.title} ({w.year})" for w in candidates[cid].matched_works[:2]],
                "active_reviews": reports[cid].active_reviews} for _, cid, _ in top]
    user = f"Manuscript: {manuscript['title']}\n\nCandidates (JSON):\n{json.dumps(payload, indent=1)}"
    fallback = lambda: RankerReasons(reasons={cid: _template_reason(candidates[cid], reports[cid])  # noqa: E731
                                              for _, cid, _ in top})
    reasons, provider = await ctx.llm.complete_json("invitation_ranker", SYSTEM, user, RankerReasons, fallback)
    ranked = []
    for i, (score, cid, avail) in enumerate(top, start=1):
        reason = reasons.reasons.get(cid) or _template_reason(candidates[cid], reports[cid])
        ranked.append(RankedInvitation(author_id=cid, name=candidates[cid].name, rank=i, score=score,
                                       expertise=reports[cid].expertise, availability=round(avail, 3), reason=reason))
    return ranked, provider
