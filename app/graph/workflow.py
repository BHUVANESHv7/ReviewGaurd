"""The ReviewGuard workflow graph.

load_manuscript -> extract_topics -> resolve_authors -> find_candidates -> vet_candidates
   -> (router) widen -> find_candidates            [too few usable candidates, bounded]
   -> (router) rank_candidates -> [INTERRUPT: editor approval] -> send_invitations -> END
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from app.agents import candidate_finder, conflict_checker, invitation_ranker, topic_extractor
from app.agents.base import RunContext
from app.conflict.rules import AuthorContext, ManuscriptContext
from app.graph.engine import END, Graph
from app.mcp_client import ToolError, ToolUnavailable
from app.schemas import (
    Affiliation, Candidate, ConflictReport, InvitationResult, LinkedRecord, ManuscriptTopics, Verdict,
)


# ------------------------------------------------------------ helpers ------
def load_manuscript_row(store, manuscript_id: str) -> dict:
    m = store.one("SELECT * FROM manuscripts WHERE id = ?", (manuscript_id,))
    if not m:
        raise KeyError(f"manuscript {manuscript_id} not found")
    authors = store.query("SELECT name, email, orcid FROM manuscript_authors WHERE manuscript_id=? ORDER BY position",
                          (manuscript_id,))
    return {"id": m["id"], "title": m["title"], "abstract": m["abstract"], "keywords": json.loads(m["keywords"]),
            "submitted_year": m["submitted_year"], "authors": authors,
            "suggested_reviewers": json.loads(m["suggested_reviewers"])}


def ms_to_dict(ms: ManuscriptContext) -> dict:
    return {"submitted_year": ms.submitted_year, "unresolved_authors": ms.unresolved_authors,
            "authors": [{"author_id": a.author_id, "name": a.name,
                         "affiliations": [x.model_dump() for x in a.affiliations],
                         "coauthor_ids": sorted(a.coauthor_ids), "coauthor_names": a.coauthor_names,
                         "coauthor_clusters": a.coauthor_clusters, "via_id": a.via_id, "via_name": a.via_name,
                         "link": a.link.model_dump() if a.link else None}
                        for a in ms.authors]}


def ms_from_dict(d: dict) -> ManuscriptContext:
    return ManuscriptContext(
        submitted_year=d["submitted_year"], unresolved_authors=d["unresolved_authors"],
        authors=[AuthorContext(author_id=a["author_id"], name=a["name"],
                               affiliations=[Affiliation.model_validate(x) for x in a["affiliations"]],
                               coauthor_ids=set(a["coauthor_ids"]), coauthor_names=a["coauthor_names"],
                               coauthor_clusters=a.get("coauthor_clusters") or {}, via_id=a.get("via_id"),
                               via_name=a.get("via_name"),
                               link=LinkedRecord.model_validate(a["link"]) if a.get("link") else None)
                 for a in d["authors"]])


def idempotency_key(manuscript_id: str, reviewer_id: str) -> str:
    return hashlib.sha256(f"{manuscript_id}:{reviewer_id}".encode()).hexdigest()[:32]


# -------------------------------------------------------------- nodes ------
async def n_load_manuscript(state: dict, ctx: RunContext) -> dict:
    m = load_manuscript_row(ctx.store, state["manuscript_id"])
    found = topic_extractor.detect_injection(f"{m['title']} {m['abstract']}")
    warnings = list(state.get("warnings", []))
    if found:
        warnings.append(f"Possible prompt injection in manuscript text: {found}. Treated as data; rules unaffected.")
        ctx.tracer.emit("warning", "load_manuscript", message="prompt injection pattern detected", patterns=found)
    return {"manuscript": m, "injection_detected": bool(found), "warnings": warnings}


async def n_extract_topics(state: dict, ctx: RunContext) -> dict:
    topics, provider = await topic_extractor.run(ctx, state["manuscript"])
    ctx.tracer.emit("topics", "topic_extractor", provider=provider, topics=topics.topics, keywords=topics.keywords)
    return {"topics": topics.model_dump(), "topics_provider": provider}


async def n_confirm_topics(state: dict, ctx: RunContext) -> dict:
    """Runs once the editor has confirmed the topics (the run pauses before this node)."""
    c = state.get("topics_confirmed") or {}
    ctx.tracer.emit("topics_confirmed", "editor", by=c.get("by"), changed=c.get("changed", False),
                    topics=state["topics"]["topics"], keywords=state["topics"]["keywords"])
    return {}


async def n_resolve_authors(state: dict, ctx: RunContext) -> dict:
    ms, warnings = await conflict_checker.resolve_manuscript_authors(ctx, state["manuscript"])
    return {"ms_context": ms_to_dict(ms), "warnings": list(state.get("warnings", [])) + warnings}


async def n_find_candidates(state: dict, ctx: RunContext) -> dict:
    ms = ms_from_dict(state["ms_context"])
    found = await candidate_finder.run(ctx, state["manuscript"], ManuscriptTopics.model_validate(state["topics"]),
                                       sorted(ms.author_ids), state.get("widen_round", 0))
    cands = dict(state.get("candidates", {}))
    for c in found:
        if c.author_id not in cands:
            cands[c.author_id] = c.model_dump()
    return {"candidates": cands}


async def n_vet_candidates(state: dict, ctx: RunContext) -> dict:
    ms = ms_from_dict(state["ms_context"])
    cands = [Candidate.model_validate(c) for c in state["candidates"].values()]
    already = dict(state.get("reports", {}))
    query = candidate_finder.manuscript_query(state["manuscript"], ManuscriptTopics.model_validate(state["topics"]))
    new = await conflict_checker.run(ctx, ms, cands, already, query)
    already.update({k: v.model_dump(mode="json") for k, v in new.items()})
    counts: dict[str, int] = {}
    for r in already.values():
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    ctx.tracer.emit("vetting_summary", "conflict_checker", counts=counts,
                    usable=conflict_checker.count_usable(already))
    return {"reports": already}


async def n_widen(state: dict, ctx: RunContext) -> dict:
    w = state.get("widen_round", 0) + 1
    ctx.tracer.emit("widen", "router", round=w, reason="too few usable candidates")
    return {"widen_round": w}


def route_after_vetting(ctx_policy):
    def _route(state: dict) -> str:
        usable = conflict_checker.count_usable(state["reports"])
        if usable < ctx_policy.min_clear_candidates and state.get("widen_round", 0) < ctx_policy.max_widen_rounds:
            return "widen"
        return "rank_candidates"
    return _route


async def n_rank_candidates(state: dict, ctx: RunContext) -> dict:
    cands = {k: Candidate.model_validate(v) for k, v in state["candidates"].items()}
    reports = {k: ConflictReport.model_validate(v) for k, v in state["reports"].items()}
    affiliations = sorted({a["name"] for au in state.get("ms_context", {}).get("authors", [])
                           for a in au.get("affiliations", [])})
    ranked, provider = await invitation_ranker.run(ctx, state["manuscript"], cands, reports, affiliations)
    cats = invitation_ranker.categorize(reports)
    ctx.tracer.emit("shortlist", "invitation_ranker", provider=provider,
                    shortlist=[(r.author_id, r.name, r.score) for r in ranked],
                    **{k: len(v) for k, v in cats.items()})
    panel = await invitation_ranker.expertise_panel(ctx, state["manuscript"],
                                                    ManuscriptTopics.model_validate(state["topics"]), cands, reports)
    return {"shortlist": [r.model_dump() for r in ranked], "categories": cats, "ranker_provider": provider,
            "expertise_coverage": panel}


async def n_send_invitations(state: dict, ctx: RunContext) -> dict:
    appr = state["approval"]
    ms_id = state["manuscript"]["id"]
    reasons = {r["author_id"]: r["reason"] for r in state.get("shortlist", [])}
    sent, errors = list(state.get("invitations", [])), []
    done = {i["reviewer_id"] for i in sent}
    unavailable = 0
    for rid in appr["reviewer_ids"]:
        if rid in done:
            continue
        rep = state["reports"].get(rid)
        if rep is None or rid.startswith("unresolved:"):
            errors.append({"reviewer_id": rid, "error": "not a vetted, resolvable candidate"})
            continue
        if rep["verdict"] == Verdict.CONFLICT.value:
            errors.append({"reviewer_id": rid, "error": "CONFLICT verdict: cannot be invited"})
            continue
        if rep["verdict"] in (Verdict.FLAG.value, Verdict.UNVERIFIED.value) and rid not in appr.get("override_ids", []):
            errors.append({"reviewer_id": rid, "error": f"{rep['verdict']} needs explicit editor override"})
            continue
        msg = (f"Dear {rep['candidate_name']},\n\nWe invite you to review \"{state['manuscript']['title']}\".\n"
               f"Why you: {reasons.get(rid, 'your expertise matches this manuscript.')}\n\n"
               f"Please reply with any competing interests.\n-- {appr.get('editor', 'Editor')}")
        try:
            res = await ctx.toolbox.call("send_invitation", {
                "manuscript_id": ms_id, "reviewer_id": rid, "idempotency_key": idempotency_key(ms_id, rid),
                "message": msg, "run_id": ctx.run_id}, InvitationResult, agent="send_invitations")
            sent.append(res.model_dump())
            ctx.tracer.emit("invitation", "send_invitations", reviewer=rid, status=res.status,
                            invitation_id=res.invitation_id)
        except ToolUnavailable as e:
            unavailable += 1
            errors.append({"reviewer_id": rid, "error": e.message})
        except ToolError as e:
            errors.append({"reviewer_id": rid, "error": e.message})
    ctx.store.audit(appr.get("editor", "editor"), "invitations_sent",
                    {"run_id": ctx.run_id, "sent": [i["reviewer_id"] for i in sent], "errors": errors})
    if unavailable and not sent:
        # Nothing could be sent because editorial-mcp is down: fail the run so it can be resumed later.
        raise ToolUnavailable("send_invitation", "editorial-mcp unavailable; run can be resumed")
    return {"invitations": sent, "send_errors": errors,
            "_final_status": "completed" if not errors else "completed_with_errors"}


def build_graph(policy) -> Graph:
    g = Graph(entry="load_manuscript", interrupt_before={"send_invitations"})
    g.add_node("load_manuscript", n_load_manuscript).add_edge("load_manuscript", "extract_topics")
    if policy.topics.require_confirmation:  # a person confirms the AI's topics before anything depends on them
        g.add_node("extract_topics", n_extract_topics).add_edge("extract_topics", "confirm_topics")
        g.add_node("confirm_topics", n_confirm_topics).add_edge("confirm_topics", "resolve_authors")
        g.add_pause("confirm_topics", "topics_confirmed", "awaiting_topics", "waiting for the editor to confirm the topics")
    else:
        g.add_node("extract_topics", n_extract_topics).add_edge("extract_topics", "resolve_authors")
    g.add_node("resolve_authors", n_resolve_authors).add_edge("resolve_authors", "find_candidates")
    g.add_node("find_candidates", n_find_candidates).add_edge("find_candidates", "vet_candidates")
    g.add_node("vet_candidates", n_vet_candidates).add_conditional_edges("vet_candidates", route_after_vetting(policy))
    g.add_node("widen", n_widen).add_edge("widen", "find_candidates")
    g.add_node("rank_candidates", n_rank_candidates).add_edge("rank_candidates", "send_invitations")
    g.add_node("send_invitations", n_send_invitations).add_edge("send_invitations", END)
    return g


__all__ = ["build_graph", "load_manuscript_row", "idempotency_key", "asdict"]
