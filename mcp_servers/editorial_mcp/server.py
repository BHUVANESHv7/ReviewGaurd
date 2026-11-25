"""editorial-mcp: reviewer workload, invitations and reviewer replies (the only tools with side effects).

send_invitation is idempotent: the idempotency key is UNIQUE in the database,
so a retried or double-clicked approval can never email a reviewer twice.
Emails go to a mock outbox folder, never to real people.

record_reviewer_response is idempotent per invitation: the first reply on file wins.
list_reviewer_responses also works as a mock inbox: when the sample data scripted a reply for an
invited reviewer (table scripted_replies), it is delivered the first time the manuscript is listed.

Run standalone:  python -m mcp_servers.editorial_mcp.server
"""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import connect  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from app.schemas import (  # noqa: E402
    AwaitingReply, Declaration, InvitationResponseResult, InvitationResult, ReviewerInvitations, ReviewerLoad,
    ReviewerResponse, ReviewerResponses,
)
from mcp_servers.faults import inject  # noqa: E402

logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
mcp = MCPServer("editorial-mcp", instructions="Editorial office: reviewer load and invitations.", log_level="WARNING")


def _db() -> sqlite3.Connection:
    path = get_settings().db_path
    if not Path(path).exists():
        raise ToolError(f"PERMANENT: database not found at {path}")
    return connect(path)


@mcp.tool()
def get_reviewer_load(author_id: str) -> ReviewerLoad:
    """How many reviews this person is handling now. known=False means no editorial history."""
    inject("get_reviewer_load")
    conn = _db()
    try:
        row = conn.execute("SELECT * FROM reviewer_load WHERE author_id = ?", (author_id,)).fetchone()
        if row is None:
            return ReviewerLoad(author_id=author_id, active_reviews=0, completed_last_year=0, known=False)
        return ReviewerLoad(author_id=author_id, active_reviews=row["active_reviews"],
                            completed_last_year=row["completed_last_year"], known=True)
    finally:
        conn.close()


@mcp.tool()
def send_invitation(manuscript_id: str, reviewer_id: str, idempotency_key: str, message: str = "",
                    run_id: str = "") -> InvitationResult:
    """Invite a reviewer. Safe to retry: the same idempotency_key always returns the same invitation."""
    inject("send_invitation")
    if len(idempotency_key) < 8:
        raise ToolError("INVALID: idempotency_key too short")
    conn = _db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM manuscripts WHERE id = ?", (manuscript_id,)).fetchone() is None:
            conn.rollback()
            raise ToolError(f"NOT_FOUND: manuscript {manuscript_id}")
        reviewer = conn.execute("SELECT name, email FROM authors WHERE id = ?", (reviewer_id,)).fetchone()
        if reviewer is None:
            conn.rollback()
            raise ToolError(f"NOT_FOUND: reviewer {reviewer_id}")
        existing = conn.execute("SELECT id FROM invitations WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
        if existing:
            conn.rollback()
            return InvitationResult(invitation_id=existing["id"], status="already_sent",
                                    reviewer_id=reviewer_id, manuscript_id=manuscript_id)
        inv_id = f"INV-{uuid.uuid4().hex[:10]}"
        conn.execute("INSERT INTO invitations VALUES (?,?,?,?,?,?,?,?)",
                     (inv_id, manuscript_id, reviewer_id, idempotency_key, "sent", run_id, message, time.time()))
        conn.execute("""INSERT INTO reviewer_load(author_id, active_reviews, completed_last_year) VALUES (?,1,0)
                        ON CONFLICT(author_id) DO UPDATE SET active_reviews = active_reviews + 1""", (reviewer_id,))
        conn.commit()
    finally:
        conn.close()
    outbox = get_settings().outbox_dir
    outbox.mkdir(parents=True, exist_ok=True)
    (outbox / f"{inv_id}.eml").write_text(
        f"To: {reviewer['name']} <{reviewer['email'] or 'no-email-on-file'}>\n"
        f"Subject: Invitation to review manuscript {manuscript_id}\n\n{message}\n")
    return InvitationResult(invitation_id=inv_id, status="created", reviewer_id=reviewer_id,
                            manuscript_id=manuscript_id)


@mcp.tool()
def list_invitations(manuscript_id: str) -> dict:
    """All invitations already sent for a manuscript."""
    inject("list_invitations")
    conn = _db()
    try:
        rows = conn.execute("SELECT id, reviewer_id, status, created_at, run_id FROM invitations "
                            "WHERE manuscript_id = ? ORDER BY created_at", (manuscript_id,)).fetchall()
        return {"manuscript_id": manuscript_id, "invitations": [dict(r) for r in rows]}
    finally:
        conn.close()


def _response(row, created: bool) -> ReviewerResponse:
    return ReviewerResponse(invitation_id=row["invitation_id"], manuscript_id=row["manuscript_id"],
                            reviewer_id=row["reviewer_id"], accepted=bool(row["accepted"]),
                            declaration=json.loads(row["declaration"]) if row["declaration"] else None,
                            source=row["source"], received_at=row["received_at"], created=created)


def _store_response(conn: sqlite3.Connection, inv, accepted: bool, declaration: dict | None,
                    source: str) -> ReviewerResponse:
    """Validate and insert one reply inside the caller's transaction. Returns the existing reply if any."""
    existing = conn.execute("SELECT * FROM reviewer_responses WHERE invitation_id = ?", (inv["id"],)).fetchone()
    if existing:
        return _response(existing, created=False)
    decl = None
    if accepted:
        if declaration is None:
            raise ToolError("INVALID: an accepted invitation needs a competing-interest declaration "
                            "(use none_declared=true when there is nothing to declare)")
        try:
            decl = Declaration.model_validate({"reviewer_id": inv["reviewer_id"], **declaration})
        except ValidationError as e:
            raise ToolError(f"INVALID: declaration: {e.errors(include_url=False)[:3]}") from e
        if decl.reviewer_id != inv["reviewer_id"]:
            raise ToolError(f"INVALID: declaration is for {decl.reviewer_id}, invitation is for {inv['reviewer_id']}")
    elif declaration is not None:
        raise ToolError("INVALID: a declined invitation takes no declaration")
    now = time.time()
    conn.execute("INSERT INTO reviewer_responses VALUES (?,?,?,?,?,?,?)",
                 (inv["id"], inv["manuscript_id"], inv["reviewer_id"], int(accepted),
                  decl.model_dump_json() if decl else None, source, now))
    conn.execute("UPDATE invitations SET status = ? WHERE id = ?", ("accepted" if accepted else "declined", inv["id"]))
    row = conn.execute("SELECT * FROM reviewer_responses WHERE invitation_id = ?", (inv["id"],)).fetchone()
    return _response(row, created=True)


@mcp.tool()
def record_reviewer_response(invitation_id: str, accepted: bool, declaration: dict | None = None) -> ReviewerResponse:
    """Record a reviewer's reply to an invitation. An acceptance needs a declaration: either
    {"none_declared": true} or {"items": [{"type": "coauthorship", "author_name": "...", "year": 2024, "note": ""}]}.
    Types: coauthorship, institution, advisor_student, family, personal, financial, other.
    Safe to retry: if a reply is already on file it is returned unchanged (created=false)."""
    inject("record_reviewer_response")
    conn = _db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        inv = conn.execute("SELECT * FROM invitations WHERE id = ?", (invitation_id,)).fetchone()
        if inv is None:
            conn.rollback()
            raise ToolError(f"NOT_FOUND: invitation {invitation_id}")
        try:
            res = _store_response(conn, inv, accepted, declaration, "recorded")
        except ToolError:
            conn.rollback()
            raise
        conn.commit()
        return res
    finally:
        conn.close()


@mcp.tool()
def withdraw_invitation(invitation_id: str, message: str) -> InvitationResponseResult:
    """Withdraw an invitation (e.g. the editor confirmed a conflict) and send the reviewer a neutral message.
    Idempotent: withdrawing again changes nothing (changed=false). Frees the review slot it had reserved."""
    inject("withdraw_invitation")
    if not message or len(message) > 2000:
        raise ToolError("INVALID: give a message of at most 2000 characters")
    conn = _db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        inv = conn.execute("SELECT i.*, a.name, a.email FROM invitations i JOIN authors a ON a.id = i.reviewer_id "
                           "WHERE i.id = ?", (invitation_id,)).fetchone()
        if inv is None:
            conn.rollback()
            raise ToolError(f"NOT_FOUND: invitation {invitation_id}")
        changed = inv["status"] != "withdrawn"
        if changed:
            conn.execute("UPDATE invitations SET status = 'withdrawn' WHERE id = ?", (invitation_id,))
            conn.execute("UPDATE reviewer_load SET active_reviews = MAX(0, active_reviews - 1) WHERE author_id = ?",
                         (inv["reviewer_id"],))
        conn.commit()
    finally:
        conn.close()
    if changed:
        outbox = get_settings().outbox_dir
        outbox.mkdir(parents=True, exist_ok=True)
        (outbox / f"{invitation_id}-withdrawn.eml").write_text(
            f"To: {inv['name']} <{inv['email'] or 'no-email-on-file'}>\n"
            f"Subject: Update on your invitation to review manuscript {inv['manuscript_id']}\n\n{message}\n")
    return InvitationResponseResult(invitation_id=invitation_id, reviewer_id=inv["reviewer_id"],
                                    manuscript_id=inv["manuscript_id"], status="withdrawn", changed=changed)


@mcp.tool()
def list_reviewer_invitations(reviewer_id: str) -> ReviewerInvitations:
    """One reviewer's own invitations with each manuscript's title, abstract and keywords (never its authors),
    newest first. For the reviewer portal."""
    inject("list_reviewer_invitations")
    conn = _db()
    try:
        rows = conn.execute("""
            SELECT i.id, i.manuscript_id, i.run_id, i.status, i.created_at, m.title, m.abstract, m.keywords,
                   m.submitted_year
            FROM invitations i JOIN manuscripts m ON m.id = i.manuscript_id
            WHERE i.reviewer_id = ? ORDER BY i.created_at DESC, i.id
        """, (reviewer_id,)).fetchall()
        return ReviewerInvitations(reviewer_id=reviewer_id, invitations=[{
            "invitation_id": r["id"], "manuscript_id": r["manuscript_id"], "run_id": r["run_id"] or None,
            "status": r["status"], "sent_at": r["created_at"], "title": r["title"], "abstract": r["abstract"],
            "keywords": json.loads(r["keywords"] or "[]"), "submitted_year": r["submitted_year"]} for r in rows])
    finally:
        conn.close()


@mcp.tool()
def record_invitation_response(invitation_id: str, response: str) -> InvitationResponseResult:
    """Record whether a reviewer accepted or declined an invitation ("accepted" or "declined"), without a
    competing-interest declaration (use record_reviewer_response when the reply includes one). The first answer
    wins: recording again returns the status on file (changed=false). A decline is also stored as the reply."""
    inject("record_invitation_response")
    if response not in ("accepted", "declined"):
        raise ToolError("INVALID: response must be accepted or declined")
    conn = _db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        inv = conn.execute("SELECT * FROM invitations WHERE id = ?", (invitation_id,)).fetchone()
        if inv is None:
            conn.rollback()
            raise ToolError(f"NOT_FOUND: invitation {invitation_id}")
        changed = False
        if inv["status"] == "sent":
            changed = True
            if response == "declined":
                _store_response(conn, inv, False, None, "recorded")  # also sets status = declined
            else:
                conn.execute("UPDATE invitations SET status = 'accepted' WHERE id = ?", (invitation_id,))
        conn.commit()
        status = conn.execute("SELECT status FROM invitations WHERE id = ?", (invitation_id,)).fetchone()["status"]
        return InvitationResponseResult(invitation_id=invitation_id, reviewer_id=inv["reviewer_id"],
                                        manuscript_id=inv["manuscript_id"], status=status, changed=changed)
    finally:
        conn.close()


@mcp.tool()
def list_reviewer_responses(manuscript_id: str) -> ReviewerResponses:
    """Replies received for a manuscript's invitations, plus the invitations still awaiting a reply."""
    inject("list_reviewer_responses")
    conn = _db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM manuscripts WHERE id = ?", (manuscript_id,)).fetchone() is None:
            conn.rollback()
            raise ToolError(f"NOT_FOUND: manuscript {manuscript_id}")
        # mock inbox: deliver scripted replies for invited reviewers that have not replied yet
        due = conn.execute("""SELECT i.*, s.accepted AS s_accepted, s.declaration AS s_declaration
                              FROM invitations i JOIN scripted_replies s
                                ON s.manuscript_id = i.manuscript_id AND s.reviewer_id = i.reviewer_id
                              LEFT JOIN reviewer_responses r ON r.invitation_id = i.id
                              WHERE i.manuscript_id = ? AND r.invitation_id IS NULL""", (manuscript_id,)).fetchall()
        for inv in due:
            _store_response(conn, inv, bool(inv["s_accepted"]),
                            json.loads(inv["s_declaration"]) if inv["s_declaration"] else None, "simulated")
        conn.commit()
        rows = conn.execute("SELECT * FROM reviewer_responses WHERE manuscript_id = ? ORDER BY received_at, invitation_id",
                            (manuscript_id,)).fetchall()
        awaiting = conn.execute("""SELECT i.id, i.reviewer_id FROM invitations i
                                   LEFT JOIN reviewer_responses r ON r.invitation_id = i.id
                                   WHERE i.manuscript_id = ? AND r.invitation_id IS NULL ORDER BY i.created_at""",
                                (manuscript_id,)).fetchall()
        return ReviewerResponses(manuscript_id=manuscript_id, responses=[_response(r, created=False) for r in rows],
                                 awaiting=[AwaitingReply(invitation_id=a["id"], reviewer_id=a["reviewer_id"])
                                           for a in awaiting])
    finally:
        conn.close()


if __name__ == "__main__":
    mcp.run()
