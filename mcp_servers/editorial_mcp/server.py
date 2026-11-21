"""editorial-mcp: reviewer workload and invitations (the only tool with side effects).

send_invitation is idempotent: the idempotency key is UNIQUE in the database,
so a retried or double-clicked approval can never email a reviewer twice.
Emails go to a mock outbox folder, never to real people.

Run standalone:  python -m mcp_servers.editorial_mcp.server
"""
from __future__ import annotations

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
from app.schemas import InvitationResult, ReviewerLoad  # noqa: E402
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
        rows = conn.execute("SELECT id, reviewer_id, status, created_at FROM invitations WHERE manuscript_id = ?",
                            (manuscript_id,)).fetchall()
        return {"manuscript_id": manuscript_id, "invitations": [dict(r) for r in rows]}
    finally:
        conn.close()


if __name__ == "__main__":
    mcp.run()
