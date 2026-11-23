"""Complementary reviewer panel: greedy weighted set cover over manuscript components.

Each step adds the reviewer with the largest gain:

    gain = sum over components of  U(max(panel best, reviewer score)) - U(panel best)
           + weight_availability * availability
    U(score) = score/100 + 0.5 * [score >= Medium] + 0.5 * [score >= High]

so a reviewer who lifts an uncovered component to Medium or High is worth far more than one who repeats what the
panel already knows (a near-duplicate of a chosen reviewer gains almost nothing), and among equals the less loaded
reviewer wins. Greedy selection is the standard approximation for weighted set cover (within a ln(n) factor of the
optimum) and, unlike an exact solver, explains itself step by step.

Only `eligible` reviewers (CLEAR, under the review limit) are picked automatically. The editor can add reviewers
(`include`): eligible, overloaded or needs_override ones (the latter still need a written override at approval),
never excluded ones (CONFLICT, unknown person). The editor can also remove reviewers (`exclude`).
"""
from __future__ import annotations

from app.expertise.coverage import ELIGIBLE, EXCLUDED, NEEDS_OVERRIDE, OVERLOADED
from app.schemas import Policy

LEVEL_BONUS = 0.5


class PanelError(ValueError):
    """The editor asked for something the conflict rules forbid (e.g. adding a CONFLICT reviewer)."""


def _utility(score: int, p: Policy) -> float:
    return score / 100 + LEVEL_BONUS * (score >= p.expertise_medium) + LEVEL_BONUS * (score >= p.expertise_high)


def _lvl(score: int, p: Policy) -> str:
    return "High" if score >= p.expertise_high else "Medium" if score >= p.expertise_medium else "Low"


def select(cov: dict, p: Policy, size: int | None = None, include: list[str] | None = None,
           exclude: list[str] | None = None) -> dict:
    """Pick a panel from a coverage matrix (coverage.build). Returns members with reasons, per-component
    coverage, uncovered components and notes. Raises PanelError for an include the rules forbid."""
    size = size or p.panel_size
    include, exclude = list(dict.fromkeys(include or [])), set(exclude or [])
    comps = [c["name"] for c in cov["components"]]
    rv = {r["author_id"]: r for r in cov["reviewers"]}
    M = cov["matrix"]
    for cid in include:
        if cid not in rv:
            raise PanelError(f"{cid} is not a candidate of this run")
        if rv[cid]["eligibility"] == EXCLUDED:
            raise PanelError(f"{rv[cid]['name']} cannot join the panel: {rv[cid]['eligibility_reason']}")
        if cid in exclude:
            raise PanelError(f"{rv[cid]['name']} is both added and removed")

    best = {c: 0 for c in comps}
    members: list[dict] = []

    def gain(cid: str) -> tuple[float, float]:
        cov_gain = sum(_utility(max(best[c], M[cid][c]["score"]), p) - _utility(best[c], p) for c in comps)
        return cov_gain, cov_gain + p.weight_availability * rv[cid]["availability"]

    def add(cid: str, manual: bool) -> None:
        cov_gain, _ = gain(cid)
        before = dict(best)
        for c in comps:
            best[c] = max(best[c], M[cid][c]["score"])
        members.append({"author_id": cid, "name": rv[cid]["name"], "manual": manual, "gain": round(cov_gain, 3),
                        "before": before})

    for cid in include[:size]:
        add(cid, True)
    pool = [cid for cid, r in rv.items() if r["eligibility"] == ELIGIBLE and cid not in exclude
            and cid not in include]
    while len(members) < size and pool:
        pool.sort(key=lambda cid: (-gain(cid)[1], -rv[cid]["expertise"], cid))
        add(pool.pop(0), False)

    # who is the panel's strongest on each component
    coverage = {}
    for c in comps:
        top = max(members, key=lambda m: (M[m["author_id"]][c]["score"], -members.index(m)), default=None)
        score = M[top["author_id"]][c]["score"] if top else 0
        coverage[c] = {"best_score": score, "level": _lvl(score, p),
                       "by": top["author_id"] if top and score > 0 else None}
    uncovered = []
    for c in comps:
        if coverage[c]["level"] != "Low":
            continue
        cands = sorted(rv, key=lambda cid: -M[cid][c]["score"])
        best_any = cands[0] if cands else None
        best_ok = next((cid for cid in cands if rv[cid]["eligibility"] == ELIGIBLE and cid not in exclude), None)
        uncovered.append({
            "component": c, "best_panel_score": coverage[c]["best_score"],
            "best_eligible": ({"author_id": best_ok, "name": rv[best_ok]["name"], "score": M[best_ok][c]["score"]}
                              if best_ok else None),
            "best_any": ({"author_id": best_any, "name": rv[best_any]["name"], "score": M[best_any][c]["score"],
                          "verdict": rv[best_any]["verdict"], "eligibility": rv[best_any]["eligibility"]}
                         if best_any else None)})

    out_members = []
    for i, m in enumerate(members, start=1):
        cid, r = m["author_id"], rv[m["author_id"]]
        strongest = [c for c in comps if coverage[c]["by"] == cid and coverage[c]["level"] != "Low"]
        lifted = [c for c in comps if M[cid][c]["score"] > m["before"][c] and _lvl(M[cid][c]["score"], p) !=
                  _lvl(m["before"][c], p)]
        parts = []
        if m["manual"]:
            parts.append("Added by the editor")
        if strongest:
            parts.append("Panel's strongest on " + ", ".join(
                f"{c} ({M[cid][c]['level']}, {M[cid][c]['score']})" for c in strongest))
        elif lifted:
            parts.append("Raises " + ", ".join(f"{c} to {M[cid][c]['level']} ({M[cid][c]['score']})" for c in lifted))
        elif comps:
            top = max(comps, key=lambda c: M[cid][c]["score"])
            second = f"a second opinion on {top} ({M[cid][top]['level']}, {M[cid][top]['score']})"
            all_covered = all(_lvl(m["before"][c], p) != "Low" for c in comps)
            parts.append(("All components were already covered; adds " if all_covered else
                          "No remaining candidate raises an uncovered component; adds ") + second)
        load = ("review load unknown" if r["active_reviews"] is None
                else f"{r['active_reviews']} active review(s), limit {p.max_active_reviews}")
        parts.append(load)
        if r["eligibility"] == NEEDS_OVERRIDE:
            parts.append(f"{r['verdict']}: approval needs a written override")
        elif r["eligibility"] == OVERLOADED:
            parts.append("at the review limit (R8)")
        out_members.append({"rank": i, "author_id": cid, "name": m["name"], "manual": m["manual"],
                            "verdict": r["verdict"], "eligibility": r["eligibility"], "gain": m["gain"],
                            "covers": strongest, "reason": "; ".join(parts) + ".",
                            "evidence": {c: M[cid][c]["evidence"][:1] for c in comps if M[cid][c]["evidence"]}})

    notes = []
    eligible_n = sum(1 for r in rv.values() if r["eligibility"] == ELIGIBLE and r["author_id"] not in exclude)
    if len(members) < size:
        notes.append(f"Only {len(members)} of {size} reviewers could be chosen: {eligible_n} candidate(s) are CLEAR "
                     f"and under the review limit. Add FLAG, UNVERIFIED or overloaded candidates by hand (with an "
                     f"override at approval) or widen the search in a new run.")
    if len(include) > size:
        notes.append(f"{len(include)} reviewers were added by hand; the panel size is {size}, so only the first "
                     f"{size} are used.")
    excluded_hi = [r["name"] for cid, r in rv.items() if r["eligibility"] == EXCLUDED
                   and any(M[cid][c]["level"] == "High" for c in comps)]
    if excluded_hi:
        notes.append("High expertise but excluded by the conflict rules: " + ", ".join(excluded_hi[:5])
                     + (" ..." if len(excluded_hi) > 5 else "") + ".")
    return {"size": size, "members": out_members, "coverage": coverage, "uncovered": uncovered,
            "covered": sum(1 for c in comps if coverage[c]["level"] != "Low"), "total": len(comps),
            "include": include, "exclude": sorted(exclude), "notes": notes}
