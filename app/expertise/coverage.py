"""Expertise coverage matrix: manuscript components x candidate reviewers.

Scores come from the reviewers' own papers (authors-mcp `score_components`, TF-IDF similarity against the field's
top 1%). This module only adds levels, eligibility and bookkeeping; it never computes or changes a verdict.

Eligibility is read from the Conflict Checker's report, never re-derived:
  * CONFLICT, or not in the author database -> excluded: can never join a panel, not even by hand;
  * FLAG or UNVERIFIED                       -> needs_override: never picked automatically; the editor may add
                                                them, and approval then requires the usual written override;
  * CLEAR but at the review limit (R8)       -> overloaded: not picked automatically; the editor may add them;
  * CLEAR                                    -> eligible.
"""
from __future__ import annotations

from app.schemas import ComponentScoresResult, ConflictReport, Policy, ResearchComponent, Verdict

ELIGIBLE, NEEDS_OVERRIDE, OVERLOADED, EXCLUDED = "eligible", "needs_override", "overloaded", "excluded"


def level(score: int, p: Policy) -> str:
    if score >= p.expertise_high:
        return "High"
    if score >= p.expertise_medium:
        return "Medium"
    return "Low"


def eligibility(cid: str, r: ConflictReport) -> tuple[str, str]:
    if cid.startswith("unresolved:"):
        return EXCLUDED, "Not in the author database: no publications to assess and cannot be invited"
    if r.verdict == Verdict.CONFLICT:
        return EXCLUDED, "CONFLICT: ineligible for this manuscript, whatever the expertise"
    if r.verdict in (Verdict.FLAG, Verdict.UNVERIFIED):
        return NEEDS_OVERRIDE, (f"{r.verdict.value}: never chosen automatically; the editor may add them, and "
                                f"approval needs a written override")
    if r.overloaded:
        return OVERLOADED, "CLEAR but at the review limit (R8): not chosen automatically; the editor may add them"
    return ELIGIBLE, "CLEAR and under the review limit"


def availability(r: ConflictReport, p: Policy) -> float:
    return round(max(0.0, 1.0 - (r.active_reviews or 0) / p.max_active_reviews), 3)


def build(components: list[ResearchComponent], scores: ComponentScoresResult | None,
          reports: dict[str, ConflictReport], names: dict[str, str], p: Policy) -> dict:
    """The coverage matrix as plain data (stored in the run state and sent to the dashboard)."""
    by_author = {a.author_id: {s.component: s for s in a.scores} for a in (scores.authors if scores else [])}
    reviewers, matrix = [], {}
    for cid, r in reports.items():
        elig, why = eligibility(cid, r)
        reviewers.append({"author_id": cid, "name": names.get(cid, r.candidate_name), "verdict": r.verdict.value,
                          "eligibility": elig, "eligibility_reason": why, "overloaded": r.overloaded,
                          "active_reviews": r.active_reviews, "availability": availability(r, p),
                          "expertise": r.expertise})
        cells = {}
        for comp in components:
            s = by_author.get(cid, {}).get(comp.name)
            score = s.score if s else 0
            cells[comp.name] = {"score": score, "level": level(score, p),
                                "evidence": [e.model_dump() for e in (s.evidence if s else [])]}
        matrix[cid] = cells
    best = lambda rv: max((c["score"] for c in matrix[rv["author_id"]].values()), default=0)  # noqa: E731
    reviewers.sort(key=lambda rv: (-best(rv), -rv["expertise"], rv["author_id"]))
    return {"components": [c.model_dump() for c in components],
            "thresholds": {"high": p.expertise_high, "medium": p.expertise_medium},
            "supporting_papers": scores.supporting_papers if scores else {},
            "reviewers": reviewers, "matrix": matrix,
            "method": ("Score 0-100 per component from the reviewer's own papers of the last 10 years: TF-IDF "
                       "similarity of the component to each paper, mean of the two best papers, relative to the "
                       "top 1% of authors in the database (100 = as strong as them). Evidence lists the papers.")}
