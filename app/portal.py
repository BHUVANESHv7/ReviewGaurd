"""Reviewer portal services: a reviewer's own invitations, and nothing else.

Every function takes the signed-in reviewer and only returns data about their own invitations. Data comes from
editorial-mcp (the app never reads the editorial tables directly). A reviewer never sees conflict evidence about
other candidates, rankings, other reviewers or editor notes.
"""
from __future__ import annotations

from app.db import Store
from app.mcp_client import ServerSpec, Toolbox
from app.observability import Tracer
from app.schemas import ReviewerInvitation, ReviewerInvitations

EDITORIAL = [ServerSpec("editorial-mcp", "mcp_servers.editorial_mcp.server")]


class PortalError(Exception):
    def __init__(self, message: str, status: int = 404):
        super().__init__(message)
        self.status = status


def toolbox(store: Store, settings, label: str = "portal") -> Toolbox:
    return Toolbox(Tracer(store, label), settings, servers=EDITORIAL)


async def my_invitations(tb: Toolbox, user: dict) -> list[ReviewerInvitation]:
    res = await tb.call("list_reviewer_invitations", {"reviewer_id": user["author_id"]}, ReviewerInvitations,
                        agent="portal")
    return res.invitations


async def my_invitation(tb: Toolbox, user: dict, invitation_id: str) -> ReviewerInvitation:
    """One of the reviewer's own invitations; someone else's is reported as not found (no existence leak)."""
    for inv in await my_invitations(tb, user):
        if inv.invitation_id == invitation_id:
            return inv
    raise PortalError("invitation not found", 404)
