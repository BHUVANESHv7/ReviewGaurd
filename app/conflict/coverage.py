"""Verification coverage: what the conflict check could and could not see. Pure functions, counts only.

Three levels:

    report_coverage()   one reviewer: which of the eight checks ran, which were skipped and why
    run_coverage()      one run: how many vetted (and invited) reviewers were checked completely
    journal_coverage()  all reconciled declarations: how many relationships reviewers declared that our
                        publication data should show, how many it confirmed, and the blind spots it missed

A skipped check only lowers coverage when data was missing. Checks disabled by policy, or that do not
apply (R7 for reviewers the authors did not suggest), are listed but not counted against coverage.
"""
from __future__ import annotations

from app.conflict.rules import LOOKUP_FAILED
from app.schemas import CheckCoverage, ConflictReport, Reconciliation

UNRESOLVED_AUTHOR = "A manuscript author could not be identified"


def skip_kind(summary: str) -> str:
    """Why a check was skipped: "policy", "not_applicable" or "missing_data" (from the reason rules.py gives)."""
    s = summary.lower()
    if "disabled by policy" in s:
        return "policy"
    if "not an author-suggested reviewer" in s or "no email given" in s:
        return "not_applicable"
    return "missing_data"


def report_coverage(report: ConflictReport | dict) -> CheckCoverage:
    r = report if isinstance(report, ConflictReport) else ConflictReport.model_validate(report)
    ran, missing, policy, na = 0, [], [], []
    for c in r.checks:
        if c.status in ("pass", "hit"):
            ran += 1
            continue
        kind = skip_kind(c.summary)
        if kind == "policy":
            policy.append(c.rule_id)
        elif kind == "not_applicable":
            na.append(c.rule_id)
        else:
            missing.append(c)
    unchecked = [e.text.removeprefix("Unresolved author: ") for h in r.hits
                 if h.rule_id == "R6" and h.message.startswith(UNRESOLVED_AUTHOR) for e in h.evidence]
    return CheckCoverage(ran=ran, applicable=ran + len(missing), missing_data=missing, disabled_by_policy=policy,
                         not_applicable=na, unchecked_authors=unchecked, complete=not missing and not unchecked)


def run_coverage(reports: dict[str, dict], invited: list[str] | None = None) -> dict:
    """Coverage over a run's vetted reviewers, and over the ones invited."""
    covs = {rid: report_coverage(rep) for rid, rep in reports.items()}
    missing_by_rule: dict[str, int] = {}
    for cov in covs.values():
        for c in cov.missing_data:
            missing_by_rule[c.rule_id] = missing_by_rule.get(c.rule_id, 0) + 1
    lookup_failed = sum(1 for rep in reports.values()
                        if any(h["rule_id"] == "R6" and h["message"] == LOOKUP_FAILED for h in rep.get("hits", [])))
    unchecked = sorted({a for cov in covs.values() for a in cov.unchecked_authors})
    inv = [i for i in (invited or []) if i in covs]
    return {
        "vetted": len(covs), "complete": sum(c.complete for c in covs.values()),
        "missing_by_rule": dict(sorted(missing_by_rule.items())), "lookup_failures": lookup_failed,
        "unchecked_authors": unchecked,
        "invited": len(inv), "invited_complete": sum(covs[i].complete for i in inv),
    }


def journal_coverage(rows: list[dict]) -> dict:
    """rows: {"run_id", "manuscript_id", "reconciliation": Reconciliation | dict, "checked_at"} per reviewer.

    `detectable` counts declared relationships that publication data should show and that the policy
    looks for (co-authorship, institution); `confirmed` is how many of those our data also had.
    Every data gap is listed as a blind spot.
    """
    detectable = confirmed = undeclared = outside_policy = outside_data = 0
    blind_spots: list[dict] = []
    by_kind: dict[str, dict[str, int]] = {}
    for row in rows:
        rec = row["reconciliation"]
        rec = rec if isinstance(rec, Reconciliation) else Reconciliation.model_validate(rec)
        for item in rec.items:
            o = item.outcome.value
            if o == "undeclared":
                undeclared += 1
            elif o == "outside_policy":
                outside_policy += 1
            elif o == "outside_data":
                outside_data += 1
            elif o in ("confirmed", "data_gap"):
                kind = item.declared.type.value if item.declared else "unknown"
                k = by_kind.setdefault(kind, {"declared": 0, "confirmed": 0, "not_found": 0, "check_skipped": 0})
                detectable += 1
                k["declared"] += 1
                if o == "confirmed":
                    confirmed += 1
                    k["confirmed"] += 1
                else:
                    k[item.gap_reason or "not_found"] += 1
                    blind_spots.append({
                        "run_id": row["run_id"], "manuscript_id": row["manuscript_id"],
                        "reviewer_id": rec.reviewer_id, "reviewer_name": rec.reviewer_name, "type": kind,
                        "author_name": item.declared.author_name if item.declared else None,
                        "year": item.declared.year if item.declared else None,
                        "gap_reason": item.gap_reason, "rule_ids": item.rule_ids, "checked_at": row.get("checked_at")})
    return {"reviewers_reconciled": len(rows), "detectable_declared": detectable, "confirmed_by_data": confirmed,
            "blind_spots": len(blind_spots), "undeclared_found": undeclared, "outside_policy": outside_policy,
            "outside_data": outside_data, "by_kind": dict(sorted(by_kind.items())),
            "blind_spot_list": sorted(blind_spots, key=lambda b: -(b["checked_at"] or 0))}
