"""Agent 2 - Candidate Finder: expertise search + author-suggested reviewers.

No LLM: retrieval is done by the authors-mcp search tool (hybrid TF-IDF/BM25).
Suggested reviewers are resolved to database records by email, then by name;
anyone we cannot resolve stays in the list as an UNVERIFIED placeholder rather
than silently disappearing.
"""
from __future__ import annotations

from app.agents import topic_extractor
from app.agents.base import RunContext
from app.schemas import Candidate, FindAuthorsResult, ManuscriptTopics, SearchExpertsResult


def manuscript_query(manuscript: dict, topics: ManuscriptTopics) -> str:
    """The text the expertise search matches against (also used by the possible-competitor check)."""
    return " ".join([manuscript["title"], topics.search_query, " ".join(topics.keywords), manuscript["abstract"]])


async def run(ctx: RunContext, manuscript: dict, topics: ManuscriptTopics, exclude_ids: list[str],
              widen_round: int) -> list[Candidate]:
    p = ctx.policy
    top_k = p.candidate_pool + widen_round * p.widen_step
    query = manuscript_query(manuscript, topics)
    res = await ctx.toolbox.call("search_experts", {"query": query[:4000], "top_k": top_k,
                                                    "exclude_ids": exclude_ids}, SearchExpertsResult,
                                 agent="candidate_finder")
    cands: dict[str, Candidate] = {}
    for h in res.hits:
        cands[h.author_id] = Candidate(author_id=h.author_id, name=h.name, expertise=h.score, search_rank=h.rank,
                                       sources=["search"], matched_works=h.matched_works)

    # Experts for each research component (method, application, ...): a whole-paper search favours the dominant
    # topic, so a panel that must cover every component needs its own candidates. They are vetted like everyone
    # else; their whole-paper expertise is unknown (0), so they rarely enter the top-N shortlist on their own.
    if p.component_candidates:
        for comp in topic_extractor.components_for(manuscript, topics):
            res_c = await ctx.toolbox.call("search_experts", {"query": comp.name, "top_k": p.component_candidates,
                                                              "exclude_ids": exclude_ids}, SearchExpertsResult,
                                           agent="candidate_finder")
            for h in res_c.hits:
                c = cands.get(h.author_id)
                if c is None:
                    c = cands[h.author_id] = Candidate(author_id=h.author_id, name=h.name, sources=["component"],
                                                       matched_works=h.matched_works)
                if comp.name not in c.components:
                    c.components.append(comp.name)

    for s in manuscript.get("suggested_reviewers", []):
        found = await ctx.toolbox.call("find_authors", {"email": s["email"]}, FindAuthorsResult,
                                       agent="candidate_finder")
        if not found.matches:
            found = await ctx.toolbox.call("find_authors", {"name": s["name"]}, FindAuthorsResult,
                                           agent="candidate_finder")
        if not found.matches:
            cid = f"unresolved:{s['email'].lower()}"
            cands[cid] = Candidate(author_id=cid, name=s["name"], sources=["suggested"], suggested_email=s["email"])
            continue
        if len(found.matches) > 1:
            ctx.tracer.emit("warning", "candidate_finder",
                            message=f"Suggested reviewer {s['name']} matches {len(found.matches)} records; "
                                    f"all are vetted")
        for m in found.matches:
            if m.author_id in exclude_ids:
                continue
            if m.author_id in cands:
                c = cands[m.author_id]
                c.sources = sorted(set(c.sources) | {"suggested"})
                c.suggested_email = s["email"]
            else:
                cands[m.author_id] = Candidate(author_id=m.author_id, name=m.name, sources=["suggested"],
                                               suggested_email=s["email"])
    ctx.tracer.emit("candidates_found", "candidate_finder", count=len(cands), top_k=top_k, widen_round=widen_round,
                    method=res.method, suggested=len(manuscript.get("suggested_reviewers", [])))
    return list(cands.values())
