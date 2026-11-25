"""SQLite persistence: schema creation and a small connection helper.

SQLite keeps the project zero-setup. Every table here maps 1:1 to PostgreSQL;
swap the connection for psycopg if you deploy it.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- Scholarly data (read by authors-mcp) ------------------------------------
CREATE TABLE IF NOT EXISTS institutions (
    id TEXT PRIMARY KEY, ror_id TEXT UNIQUE, name TEXT NOT NULL,
    country TEXT, email_domain TEXT
);
CREATE TABLE IF NOT EXISTS authors (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
    orcid TEXT, email TEXT, primary_topic TEXT
);
CREATE INDEX IF NOT EXISTS ix_authors_name_key ON authors(name_key);
CREATE INDEX IF NOT EXISTS ix_authors_email ON authors(email);
CREATE TABLE IF NOT EXISTS author_affiliations (
    author_id TEXT NOT NULL REFERENCES authors(id),
    institution_id TEXT NOT NULL REFERENCES institutions(id),
    start_year INTEGER NOT NULL, end_year INTEGER      -- NULL = current
);
CREATE INDEX IF NOT EXISTS ix_aff_author ON author_affiliations(author_id);
CREATE TABLE IF NOT EXISTS works (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, abstract TEXT, year INTEGER NOT NULL,
    doi TEXT, topic TEXT
);
CREATE TABLE IF NOT EXISTS authorships (
    work_id TEXT NOT NULL REFERENCES works(id),
    author_id TEXT NOT NULL REFERENCES authors(id),
    position INTEGER NOT NULL,
    PRIMARY KEY (work_id, author_id)
);
CREATE INDEX IF NOT EXISTS ix_authorships_author ON authorships(author_id);
-- Records that are probably the same person (built by `python -m data.link_records`; empty until then).
-- Stored in both directions. strength: 'same_person' or 'possible'. evidence: JSON.
CREATE TABLE IF NOT EXISTS record_links (
    author_id TEXT NOT NULL, linked_id TEXT NOT NULL, strength TEXT NOT NULL, evidence TEXT NOT NULL,
    PRIMARY KEY (author_id, linked_id)
);
-- Records joined by 'same_person' links; cluster_id is the smallest record id in the cluster.
CREATE TABLE IF NOT EXISTS author_clusters (author_id TEXT PRIMARY KEY, cluster_id TEXT NOT NULL);

-- Editorial data (read/written by editorial-mcp) ----------------------------
CREATE TABLE IF NOT EXISTS reviewer_load (
    author_id TEXT PRIMARY KEY REFERENCES authors(id),
    active_reviews INTEGER NOT NULL DEFAULT 0,
    completed_last_year INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS manuscripts (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, abstract TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '[]', submitted_year INTEGER NOT NULL,
    suggested_reviewers TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'submitted',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS manuscript_authors (
    manuscript_id TEXT NOT NULL REFERENCES manuscripts(id),
    position INTEGER NOT NULL, name TEXT NOT NULL, email TEXT, orcid TEXT,
    PRIMARY KEY (manuscript_id, position)
);
CREATE TABLE IF NOT EXISTS invitations (
    id TEXT PRIMARY KEY, manuscript_id TEXT NOT NULL, reviewer_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL, run_id TEXT,
    message TEXT, created_at REAL NOT NULL
);

-- Workflow state, traces, cost ---------------------------------------------
-- Reviewer replies to invitations, with their competing-interest declaration (editorial-mcp)
CREATE TABLE IF NOT EXISTS reviewer_responses (
    invitation_id TEXT PRIMARY KEY REFERENCES invitations(id),
    manuscript_id TEXT NOT NULL, reviewer_id TEXT NOT NULL,
    accepted INTEGER NOT NULL,
    declaration TEXT,              -- JSON Declaration; NULL when the reviewer declined
    source TEXT NOT NULL,          -- 'recorded' (entered by the editor) or 'simulated' (demo inbox)
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_responses_ms ON reviewer_responses(manuscript_id);
-- Latest reconciliation of each invited reviewer's declaration (history is in audit_log)
CREATE TABLE IF NOT EXISTS reconciliations (
    run_id TEXT NOT NULL, reviewer_id TEXT NOT NULL, invitation_id TEXT NOT NULL,
    status TEXT NOT NULL, result TEXT NOT NULL,   -- JSON Reconciliation
    report TEXT NOT NULL,                         -- JSON ConflictReport it was compared with
    checked_at REAL NOT NULL,
    PRIMARY KEY (run_id, reviewer_id)
);
-- Mock inbox: the reply each simulated reviewer sends once invited (data/realistic_replies.py; tests: planted)
CREATE TABLE IF NOT EXISTS scripted_replies (
    manuscript_id TEXT NOT NULL, reviewer_id TEXT NOT NULL,
    accepted INTEGER NOT NULL, declaration TEXT,
    PRIMARY KEY (manuscript_id, reviewer_id)
);

-- Follow-up on invitations (app/followups.py): one notice per declined / unanswered invitation
CREATE TABLE IF NOT EXISTS followup_notices (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, manuscript_id TEXT NOT NULL,
    invitation_id TEXT NOT NULL UNIQUE, reviewer_id TEXT NOT NULL,
    kind TEXT NOT NULL,                 -- 'declined' or 'no_response'
    message TEXT NOT NULL,
    suggestion TEXT,                    -- JSON {author_id, name, verdict, active_reviews, score} or NULL
    skipped TEXT NOT NULL DEFAULT '[]', -- JSON: candidates passed over, with the reason
    status TEXT NOT NULL,               -- 'open', 'invited', 'widened', 'dismissed'
    created_at REAL NOT NULL, resolved_at REAL, resolved_by TEXT,
    new_invitation_id TEXT, new_run_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_notices_run ON followup_notices(run_id);
-- Last follow-up check per run: invitation statuses as seen then
CREATE TABLE IF NOT EXISTS followup_snapshots (run_id TEXT PRIMARY KEY, checked_at REAL NOT NULL, statuses TEXT NOT NULL);
-- Demo mode only: how far the app's clock has been moved forward (app/clock.py)
CREATE TABLE IF NOT EXISTS demo_clock (id INTEGER PRIMARY KEY CHECK (id = 1), offset_seconds REAL NOT NULL);

-- Accounts (app/auth.py). Reviewers are linked to their author record. Only session token hashes are stored.
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, name TEXT NOT NULL, email TEXT,
    role TEXT NOT NULL CHECK (role IN ('editor', 'reviewer', 'author')),
    is_senior INTEGER NOT NULL DEFAULT 0, author_id TEXT, password_hash TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_users_author ON users(author_id);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

-- Declaration Reconciliation 2.0 (app/declaration_service.py). Every row is permanent: corrections are new rows
-- (a new declaration version, a new case event), enforced by the triggers below.
CREATE TABLE IF NOT EXISTS declarations (
    id TEXT PRIMARY KEY, invitation_id TEXT NOT NULL, manuscript_id TEXT NOT NULL, run_id TEXT,
    reviewer_id TEXT NOT NULL, user_id TEXT NOT NULL, version INTEGER NOT NULL, supersedes TEXT,
    questions TEXT NOT NULL,   -- JSON: the questions as asked (text after {window} substitution)
    answers TEXT NOT NULL,     -- JSON: {question_id: {answer, details}}
    free_text TEXT NOT NULL DEFAULT '', submitted_at REAL NOT NULL,
    UNIQUE (invitation_id, version)
);
CREATE TABLE IF NOT EXISTS declaration_results (
    id TEXT PRIMARY KEY, declaration_id TEXT NOT NULL REFERENCES declarations(id),
    items TEXT NOT NULL, summary TEXT NOT NULL, opens_case INTEGER NOT NULL, computed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, invitation_id TEXT NOT NULL, manuscript_id TEXT NOT NULL, run_id TEXT,
    reviewer_id TEXT NOT NULL, opened_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_cases_invitation ON cases(invitation_id);
CREATE TABLE IF NOT EXISTS case_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL REFERENCES cases(id), kind TEXT NOT NULL,
    actor_user_id TEXT, actor_name TEXT NOT NULL, actor_role TEXT NOT NULL,
    payload TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_case_events_case ON case_events(case_id);
CREATE TABLE IF NOT EXISTS data_corrections (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL, author_id TEXT NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL,
    created_by TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS declarations_no_update BEFORE UPDATE ON declarations
    BEGIN SELECT RAISE(ABORT, 'declarations are permanent: submit a new version'); END;
CREATE TRIGGER IF NOT EXISTS declarations_no_delete BEFORE DELETE ON declarations
    BEGIN SELECT RAISE(ABORT, 'declarations are permanent'); END;
CREATE TRIGGER IF NOT EXISTS declaration_results_no_update BEFORE UPDATE ON declaration_results
    BEGIN SELECT RAISE(ABORT, 'results are permanent'); END;
CREATE TRIGGER IF NOT EXISTS declaration_results_no_delete BEFORE DELETE ON declaration_results
    BEGIN SELECT RAISE(ABORT, 'results are permanent'); END;
CREATE TRIGGER IF NOT EXISTS cases_no_update BEFORE UPDATE ON cases
    BEGIN SELECT RAISE(ABORT, 'cases are permanent: add a case event'); END;
CREATE TRIGGER IF NOT EXISTS cases_no_delete BEFORE DELETE ON cases
    BEGIN SELECT RAISE(ABORT, 'cases are permanent'); END;
CREATE TRIGGER IF NOT EXISTS case_events_no_update BEFORE UPDATE ON case_events
    BEGIN SELECT RAISE(ABORT, 'case events are permanent'); END;
CREATE TRIGGER IF NOT EXISTS case_events_no_delete BEFORE DELETE ON case_events
    BEGIN SELECT RAISE(ABORT, 'case events are permanent'); END;
CREATE TRIGGER IF NOT EXISTS data_corrections_no_update BEFORE UPDATE ON data_corrections
    BEGIN SELECT RAISE(ABORT, 'correction notes are permanent'); END;
CREATE TRIGGER IF NOT EXISTS data_corrections_no_delete BEFORE DELETE ON data_corrections
    BEGIN SELECT RAISE(ABORT, 'correction notes are permanent'); END;

-- Author consent for external LLM use (app/consent.py): append-only; the latest row is the current value
CREATE TABLE IF NOT EXISTS manuscript_consent (
    id INTEGER PRIMARY KEY AUTOINCREMENT, manuscript_id TEXT NOT NULL,
    value TEXT NOT NULL CHECK (value IN ('granted', 'refused', 'not_asked')),
    recorded_by TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', recorded_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_consent_ms ON manuscript_consent(manuscript_id);
CREATE TRIGGER IF NOT EXISTS consent_no_update BEFORE UPDATE ON manuscript_consent
    BEGIN SELECT RAISE(ABORT, 'consent history is permanent: record a new value'); END;
CREATE TRIGGER IF NOT EXISTS consent_no_delete BEFORE DELETE ON manuscript_consent
    BEGIN SELECT RAISE(ABORT, 'consent history is permanent'); END;

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, manuscript_id TEXT NOT NULL, status TEXT NOT NULL,
    policy TEXT NOT NULL, next_node TEXT, state TEXT, error TEXT,
    created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, step INTEGER NOT NULL,
    next_node TEXT, state TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ckpt_run ON checkpoints(run_id, id);
CREATE TABLE IF NOT EXISTS conflict_reports (
    run_id TEXT NOT NULL, candidate_id TEXT NOT NULL, verdict TEXT NOT NULL,
    report TEXT NOT NULL, PRIMARY KEY (run_id, candidate_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts REAL NOT NULL,
    type TEXT NOT NULL, agent TEXT, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_events_run ON events(run_id, id);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, agent TEXT, provider TEXT,
    model TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL,
    latency_ms REAL, attempts INTEGER, ok INTEGER, error TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, server TEXT, tool TEXT,
    latency_ms REAL, attempts INTEGER, ok INTEGER, error TEXT, ts REAL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, actor TEXT NOT NULL,
    action TEXT NOT NULL, details TEXT NOT NULL
);
"""

_lock = threading.Lock()


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: Path | str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with closing_conn(db_path) as conn:
        conn.executescript(SCHEMA)


@contextmanager
def closing_conn(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


class Store:
    """Thread-safe tiny DAO used by the app process (not the MCP servers)."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        init_db(self.db_path)
        self._conn = connect(self.db_path)

    def execute(self, sql: str, params: tuple | list = ()) -> sqlite3.Cursor:
        with _lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def query(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with _lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def audit(self, actor: str, action: str, details: dict) -> None:
        self.execute("INSERT INTO audit_log(ts, actor, action, details) VALUES (?,?,?,?)",
                     (time.time(), actor, action, json.dumps(details)))

    def close(self) -> None:
        self._conn.close()
