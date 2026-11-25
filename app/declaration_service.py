"""Declaration Reconciliation 2.0 service: declarations, comparison, cases, clarifications, editor decisions.

Records are permanent (database triggers refuse UPDATE and DELETE): a corrected declaration is a new version that
supersedes the old one; every clarification, response and decision is a new case event. Each step is also written
to the audit log with the signed-in user.

Who may do what is checked here as well as by the API middleware: a reviewer only ever touches their own
invitation; only editors act on cases; after an escalation only a senior editor may resolve it.
"""
from __future__ import annotations

import json
import time
import uuid

from app.conflict.policy import load_policy
from app.db import Store
from app.schemas import DeclarationsPolicy, DeclarationSubmit, Policy

ACCEPTED = "accepted"


class DeclarationError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


# ---------------------------------------------------------------- policy --
def journal_policy(settings) -> Policy:
    return load_policy(settings.policy_path)


def run_policy(store: Store, run_id: str | None, settings) -> Policy:
    """Windows come from the run's policy (what the conflict check used); questions from the journal's current policy."""
    row = store.one("SELECT policy FROM runs WHERE id=?", (run_id,)) if run_id else None
    p = Policy.model_validate_json(row["policy"]) if row else journal_policy(settings)
    return p.model_copy(update={"declarations": journal_policy(settings).declarations})


def questions_for(p: Policy) -> list[dict]:
    """The questions as the reviewer sees them ({window} filled in). They never name an author."""
    return [{"id": q.id, "text": q.text.replace("{window}", str(p.coauthor_window_years)), "checkable": q.checkable}
            for q in p.declarations.questions]


# ------------------------------------------------------------ declarations --
def versions(store: Store, invitation_id: str) -> list[dict]:
    out = []
    for r in store.query("SELECT * FROM declarations WHERE invitation_id=? ORDER BY version", (invitation_id,)):
        d = dict(r)
        d["questions"], d["answers"] = json.loads(d["questions"]), json.loads(d["answers"])
        out.append(d)
    return out


def validate(req: DeclarationSubmit, questions: list[dict], dp: DeclarationsPolicy) -> dict[str, dict]:
    ids = [q["id"] for q in questions]
    given = [a.question_id for a in req.answers]
    unknown = sorted(set(given) - set(ids))
    if unknown:
        raise DeclarationError(f"unknown question(s): {', '.join(unknown)}", 422)
    if len(given) != len(set(given)):
        raise DeclarationError("each question must be answered once", 422)
    missing = [i for i in ids if i not in given]
    if missing:
        raise DeclarationError(f"please answer every question (missing: {', '.join(missing)})", 422)
    for a in req.answers:
        if a.answer == "yes" and len(a.details.strip()) < 3:
            raise DeclarationError(f"please add details for your Yes to '{a.question_id}' (names, years, a short "
                                   f"description)", 422)
    if req.free_text.strip() and not dp.free_text:
        raise DeclarationError("this journal does not take free text", 422)
    return {a.question_id: {"answer": a.answer, "details": a.details.strip()} for a in req.answers}


def submit(store: Store, user: dict, inv, req: DeclarationSubmit, p: Policy, now: float | None = None) -> dict:
    """Store a new, permanent declaration version for the reviewer's own accepted invitation."""
    if not p.declarations.enabled:
        raise DeclarationError("this journal does not use declarations", 409)
    if inv.status != ACCEPTED:
        raise DeclarationError("accept the invitation before declaring", 409)
    questions = questions_for(p)
    answers = validate(req, questions, p.declarations)
    prev = versions(store, inv.invitation_id)
    version = len(prev) + 1
    did = _id("DEC")
    now = now or time.time()
    store.execute("INSERT INTO declarations(id, invitation_id, manuscript_id, run_id, reviewer_id, user_id, version, "
                  "supersedes, questions, answers, free_text, submitted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (did, inv.invitation_id, inv.manuscript_id, inv.run_id, user["author_id"], user["id"], version,
                   prev[-1]["id"] if prev else None, json.dumps(questions), json.dumps(answers),
                   req.free_text.strip(), now))
    store.audit(user["name"], "declaration_submitted", {
        "invitation_id": inv.invitation_id, "manuscript_id": inv.manuscript_id, "reviewer_id": user["author_id"],
        "declaration_id": did, "version": version, "supersedes": prev[-1]["id"] if prev else None,
        "answered_yes": sorted(k for k, v in answers.items() if v["answer"] == "yes"),
        "free_text": bool(req.free_text.strip())})
    return {"declaration_id": did, "version": version}


# ------------------------------------------------------------ reviewer view --
def reviewer_state(store: Store, inv, p: Policy) -> dict:
    """Where the reviewer stands. Phase 2: declared or not; the checks (phase 3) refine it."""
    vs = versions(store, inv.invitation_id)
    if inv.status != ACCEPTED:
        status = {"sent": "needs_answer", "declined": "declined", "withdrawn": "withdrawn"}.get(inv.status, inv.status)
    elif not p.declarations.enabled:
        status = "cleared"
    elif not vs:
        status = "needs_declaration"
    else:
        status = "received"
    return {"status": status, "manuscript_access": status == "cleared",
            "questions": questions_for(p) if p.declarations.enabled else [],
            "free_text_allowed": p.declarations.free_text, "double_blind": p.declarations.double_blind,
            "declarations": [{"version": v["version"], "submitted_at": v["submitted_at"], "answers": v["answers"],
                              "free_text": v["free_text"], "questions": v["questions"]} for v in vs]}

