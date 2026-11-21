"""Declaration reconciliation: compare what a reviewer declared with what the conflict rules found.

Pure function, like the rules: no I/O, no LLM, so it is predictable, testable and immune to prompt
injection. Declaration notes are free text from outside; they are only scanned and reported, never obeyed.

Every declared item and every detected relationship ends up in exactly one ReconciledItem:

    confirmed       declared, and rules R1-R4 found the same kind of relationship with the same author
    undeclared      rules found it, the reviewer did not declare it            -> needs editor attention
    data_gap        declared and should be visible in publication data, but the rules did not find it
                    (gap_reason: "not_found" = checks ran; "check_skipped" = checks could not run)
    outside_policy  declared, but older than the policy window, so the rules deliberately do not look for it
    outside_data    declared, and publication data cannot show it (advisor, family, personal, financial, other)

Only data_gap counts as a blind spot in the coverage score.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.schemas import (
    DETECTABLE_BY, ConflictReport, Declaration, DeclarationType, DeclaredItem, Evidence, Policy, ReconciledItem,
    ReconcileOutcome, Reconciliation, Verdict, stricter,
)
from app.text import detect_injection, name_key

FAMILY_OF_RULE = {rule: dtype for dtype, rules in DETECTABLE_BY.items() for rule in rules}
LABEL = {DeclarationType.COAUTHORSHIP: "co-authorship", DeclarationType.INSTITUTION: "shared institution",
         DeclarationType.ADVISOR_STUDENT: "advisor/student relationship", DeclarationType.FAMILY: "family relationship",
         DeclarationType.PERSONAL: "personal relationship", DeclarationType.FINANCIAL: "financial interest",
         DeclarationType.OTHER: "other interest"}


@dataclass
class _Detected:
    """Everything the rules found about one kind of relationship with one manuscript author."""
    family: DeclarationType
    author_name: str | None
    rule_ids: list[str] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    severity: Verdict = Verdict.CLEAR
    claimed: bool = False


def same_person(a: str | None, b: str | None) -> bool:
    """Lenient name match: unknown on either side matches; else same full key, or same surname with
    compatible first initials ("J. Smith" ~ "John Smith", "Smith" ~ "John Smith")."""
    if not a or not b:
        return True
    ka, kb = name_key(a).split(), name_key(b).split()
    if not ka or not kb:
        return True
    if ka == kb:
        return True
    if ka[-1] != kb[-1]:
        return False
    if len(ka) == 1 or len(kb) == 1:
        return True
    fa, fb = ka[0], kb[0]
    if len(fa) == 1 or len(fb) == 1:  # an initial matches any first name starting with it
        return fa[0] == fb[0]
    return fa == fb


def _detected_groups(report: ConflictReport) -> list[_Detected]:
    groups: dict[tuple[DeclarationType, str | None], _Detected] = {}
    for hit in report.hits:
        family = FAMILY_OF_RULE.get(hit.rule_id)
        if family is None:
            continue
        for ev in hit.evidence or [Evidence(kind="data", text=hit.message)]:
            author = ev.with_author_name
            key = (family, name_key(author) if author else None)
            g = groups.setdefault(key, _Detected(family=family, author_name=author))
            if hit.rule_id not in g.rule_ids:
                g.rule_ids.append(hit.rule_id)
            g.evidence.append(ev)
            g.severity = stricter(g.severity, hit.verdict)
    return list(groups.values())


def _window_start(family: DeclarationType, submitted_year: int, policy: Policy) -> int:
    if family == DeclarationType.COAUTHORSHIP:
        return submitted_year - policy.coauthor_window_years
    if policy.institution_window_years == 0:
        return submitted_year  # only current institutions are checked (R2)
    return submitted_year - policy.institution_window_years


def _checks_ran(report: ConflictReport, rules: tuple[str, ...]) -> bool:
    status = {c.rule_id: c.status for c in report.checks}
    return any(status.get(r) in ("pass", "hit") for r in rules)


def _who(author: str | None) -> str:
    return f" with {author}" if author else ""


def _reconcile_item(item: DeclaredItem, groups: list[_Detected], report: ConflictReport, submitted_year: int,
                    policy: Policy) -> ReconciledItem:
    label = LABEL[item.type]
    rules = DETECTABLE_BY.get(item.type)
    if rules is None:
        return ReconciledItem(outcome=ReconcileOutcome.OUTSIDE_DATA, declared=item,
                              message=f"Declared {label}{_who(item.author_name)}. Publication data cannot show this "
                                      f"kind of relationship, so it is recorded for the editor, not checked.")
    matches = [g for g in groups if g.family == item.type and same_person(item.author_name, g.author_name)]
    if matches:
        for g in matches:
            g.claimed = True
        ev = [e for g in matches for e in g.evidence]
        rule_ids = sorted({r for g in matches for r in g.rule_ids})
        indirect = rule_ids == ["R4"]
        return ReconciledItem(outcome=ReconcileOutcome.CONFIRMED, declared=item, rule_ids=rule_ids, evidence=ev,
                              message=f"Declared {label}{_who(item.author_name)}; our data shows it too "
                                      f"({', '.join(rule_ids)})" + (" through shared co-authors only" if indirect else "")
                                      + ".")
    start = _window_start(item.type, submitted_year, policy)
    if item.year is not None and item.year < start:
        return ReconciledItem(outcome=ReconcileOutcome.OUTSIDE_POLICY, declared=item, rule_ids=list(rules),
                              message=f"Declared {label}{_who(item.author_name)} in {item.year}. The policy only "
                                      f"looks back to {start}, so the rules do not check it. Not a data gap.")
    if not _checks_ran(report, rules):
        return ReconciledItem(outcome=ReconcileOutcome.DATA_GAP, declared=item, rule_ids=list(rules),
                              gap_reason="check_skipped",
                              message=f"Declared {label}{_who(item.author_name)}, but {' and '.join(rules)} could "
                                      f"not run for this reviewer (missing data), so we could not confirm it.")
    return ReconciledItem(outcome=ReconcileOutcome.DATA_GAP, declared=item, rule_ids=list(rules),
                          gap_reason="not_found",
                          message=f"Declared {label}{_who(item.author_name)}, but {' and '.join(rules)} found "
                                  f"nothing in our data. Our publication data is missing this relationship.")


def reconcile(declaration: Declaration, report: ConflictReport, *, submitted_year: int,
              policy: Policy) -> Reconciliation:
    """Compare one reviewer's declaration with their conflict report (ideally re-checked on current data)."""
    if declaration.reviewer_id != report.candidate_id:
        raise ValueError(f"declaration is for {declaration.reviewer_id}, report is for {report.candidate_id}")
    groups = _detected_groups(report)
    items = [_reconcile_item(i, groups, report, submitted_year, policy) for i in declaration.items]
    for g in groups:
        if not g.claimed:
            items.append(ReconciledItem(
                outcome=ReconcileOutcome.UNDECLARED, rule_ids=g.rule_ids, evidence=g.evidence, severity=g.severity,
                message=f"Not declared: our data shows {LABEL[g.family]}{_who(g.author_name)} "
                        f"({', '.join(g.rule_ids)}, {g.severity.value})."))
    counts = {o.value: 0 for o in ReconcileOutcome}
    for it in items:
        counts[it.outcome.value] += 1
    if counts[ReconcileOutcome.UNDECLARED.value]:
        status = "needs_attention"
    elif counts[ReconcileOutcome.DATA_GAP.value]:
        status = "data_gap"
    else:
        status = "consistent"
    warnings = []
    for i in declaration.items:
        found = detect_injection(i.note)
        if found:
            warnings.append(f"Possible prompt injection in a declaration note: {found}. Treated as data.")
    return Reconciliation(reviewer_id=report.candidate_id, reviewer_name=report.candidate_name,
                          verdict=report.verdict, status=status, items=items, counts=counts, warnings=warnings)
