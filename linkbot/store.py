"""SQLite persistence layer for linkbot."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from linkbot.models import (
    ActionStatus,
    ActionType,
    AuditEvent,
    ConnectionRequest,
    ConnectionStatus,
    Contact,
    DraftAction,
    FollowUp,
    FollowUpStatus,
    Message,
    OpportunityStage,
    PostDraft,
    PostFormat,
    PostStatus,
    Priority,
    RelationshipType,
    Thread,
    TriageCategory,
)

SCHEMA_VERSION = 2


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp with Z suffix."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS id_counters (
    prefix TEXT PRIMARY KEY,
    seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
    contact_id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    linkedin_url TEXT UNIQUE,
    headline TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    role_title TEXT NOT NULL DEFAULT '',
    relationship_type TEXT NOT NULL DEFAULT 'unknown',
    opportunity_stage TEXT NOT NULL DEFAULT 'none',
    tags_json TEXT NOT NULL DEFAULT '[]',
    notes TEXT NOT NULL DEFAULT '',
    briefing_json TEXT,
    briefed_at TEXT,
    last_contacted_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES contacts(contact_id) ON DELETE CASCADE,
    subject TEXT NOT NULL DEFAULT '',
    unread_count INTEGER NOT NULL DEFAULT 0,
    triage_category TEXT NOT NULL DEFAULT 'other',
    priority TEXT NOT NULL DEFAULT 'normal',
    has_scheduling_intent INTEGER NOT NULL DEFAULT 0,
    injection_risk INTEGER NOT NULL DEFAULT 0,
    last_message_at TEXT NOT NULL,
    last_direction TEXT NOT NULL DEFAULT 'inbound',
    archived INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES threads(thread_id) ON DELETE CASCADE,
    sender_name TEXT NOT NULL,
    direction TEXT NOT NULL,
    body TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    injection_flags_json TEXT NOT NULL DEFAULT '[]',
    ingested_at TEXT NOT NULL,
    UNIQUE(thread_id, direction, sent_at, body)
);

CREATE TABLE IF NOT EXISTS draft_actions (
    action_id TEXT PRIMARY KEY,
    action_type TEXT NOT NULL,
    status TEXT NOT NULL,
    contact_id TEXT REFERENCES contacts(contact_id) ON DELETE SET NULL,
    thread_id TEXT REFERENCES threads(thread_id) ON DELETE SET NULL,
    target_ref TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    approval_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_at TEXT,
    executed_at TEXT,
    execution_step_ref TEXT,
    failure_reason TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    next_retry_at TEXT,
    retry_expires_at TEXT
);

CREATE TABLE IF NOT EXISTS followups (
    followup_id TEXT PRIMARY KEY,
    contact_id TEXT NOT NULL REFERENCES contacts(contact_id) ON DELETE CASCADE,
    thread_id TEXT REFERENCES threads(thread_id) ON DELETE SET NULL,
    due_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS connection_requests (
    request_id TEXT PRIMARY KEY,
    direction TEXT NOT NULL,
    contact_id TEXT NOT NULL REFERENCES contacts(contact_id) ON DELETE CASCADE,
    note TEXT NOT NULL DEFAULT '',
    triage_category TEXT NOT NULL DEFAULT 'other',
    priority TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'pending',
    received_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS post_drafts (
    post_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    post_format TEXT NOT NULL DEFAULT 'text',
    slides_json TEXT NOT NULL DEFAULT '[]',
    hashtags_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_threads_priority ON threads(archived, priority, last_message_at);
CREATE INDEX IF NOT EXISTS idx_drafts_status ON draft_actions(status, action_type, executed_at);
CREATE INDEX IF NOT EXISTS idx_followups_due ON followups(status, due_at);
CREATE INDEX IF NOT EXISTS idx_connections_status ON connection_requests(status, priority);
"""


class LinkStore:
    """Single-file SQLite repository supporting :memory: and WAL-mode file DBs."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_target = str(db_path)
        if self._db_target != ":memory:":
            Path(self._db_target).expanduser().parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_target)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._conn.execute("PRAGMA busy_timeout = 5000;")
        if self._db_target != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL;")
        self._init_schema()

    def __enter__(self) -> LinkStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(_SCHEMA_SQL)
            self._migrate_v1_to_v2()
            existing = self._conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?",
                (SCHEMA_VERSION,),
            ).fetchone()
            if not existing:
                self._conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, utc_now_iso()),
                )

    def _migrate_v1_to_v2(self) -> None:
        cols = {
            str(r["name"])
            for r in self._conn.execute("PRAGMA table_info(draft_actions)").fetchall()
        }
        alters = [
            ("retry_count", "INTEGER NOT NULL DEFAULT 0"),
            ("max_retries", "INTEGER NOT NULL DEFAULT 3"),
            ("next_retry_at", "TEXT"),
            ("retry_expires_at", "TEXT"),
        ]
        for col_name, col_def in alters:
            if col_name not in cols:
                self._conn.execute(
                    f"ALTER TABLE draft_actions ADD COLUMN {col_name} {col_def}"
                )

    def _next_short_id(self, prefix: str) -> str:
        row = self._conn.execute(
            "SELECT seq FROM id_counters WHERE prefix = ?",
            (prefix,),
        ).fetchone()
        next_seq = (row["seq"] + 1) if row else 1
        self._conn.execute(
            """
            INSERT INTO id_counters (prefix, seq) VALUES (?, ?)
            ON CONFLICT(prefix) DO UPDATE SET seq = excluded.seq
            """,
            (prefix, next_seq),
        )
        return f"{prefix}-{next_seq:03d}"

    def list_tables(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        ).fetchall()
        return [str(r["name"]) for r in rows]

    def journal_mode(self) -> str:
        row = self._conn.execute("PRAGMA journal_mode;").fetchone()
        return str(row[0]) if row else ""

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_contact(row: sqlite3.Row) -> Contact:
        briefing_raw = row["briefing_json"]
        return Contact(
            contact_id=row["contact_id"],
            full_name=row["full_name"],
            linkedin_url=row["linkedin_url"],
            headline=row["headline"],
            company=row["company"],
            role_title=row["role_title"],
            relationship_type=RelationshipType(row["relationship_type"]),
            opportunity_stage=OpportunityStage(row["opportunity_stage"]),
            tags=json.loads(row["tags_json"]),
            notes=row["notes"],
            briefing=json.loads(briefing_raw) if briefing_raw else None,
            briefed_at=row["briefed_at"],
            last_contacted_at=row["last_contacted_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def get_contact(self, contact_id: str) -> Contact | None:
        row = self._conn.execute(
            "SELECT * FROM contacts WHERE contact_id = ?",
            (contact_id,),
        ).fetchone()
        return self._row_to_contact(row) if row else None

    def find_contact_by_url(self, linkedin_url: str) -> Contact | None:
        row = self._conn.execute(
            "SELECT * FROM contacts WHERE linkedin_url = ?",
            (linkedin_url,),
        ).fetchone()
        return self._row_to_contact(row) if row else None

    def find_contact_by_name(self, full_name: str) -> Contact | None:
        row = self._conn.execute(
            "SELECT * FROM contacts WHERE LOWER(full_name) = LOWER(?) LIMIT 1",
            (full_name,),
        ).fetchone()
        return self._row_to_contact(row) if row else None

    def list_contacts(
        self,
        *,
        stage: OpportunityStage | None = None,
        relationship_type: RelationshipType | None = None,
        limit: int = 100,
    ) -> list[Contact]:
        clauses: list[str] = []
        params: list[Any] = []
        if stage is not None:
            clauses.append("opportunity_stage = ?")
            params.append(stage.value)
        if relationship_type is not None:
            clauses.append("relationship_type = ?")
            params.append(relationship_type.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM contacts {where} ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row_to_contact(r) for r in rows]

    def upsert_contact(
        self,
        *,
        full_name: str,
        contact_id: str | None = None,
        linkedin_url: str | None = None,
        headline: str | None = None,
        company: str | None = None,
        role_title: str | None = None,
        relationship_type: RelationshipType | None = None,
        opportunity_stage: OpportunityStage | None = None,
        tags: list[str] | None = None,
        notes: str | None = None,
        now_iso: str | None = None,
    ) -> Contact:
        now = now_iso or utc_now_iso()
        existing: Contact | None = None
        if contact_id:
            existing = self.get_contact(contact_id)
        if existing is None and linkedin_url:
            existing = self.find_contact_by_url(linkedin_url)
        if existing is None and not linkedin_url:
            existing = self.find_contact_by_name(full_name)

        with self._conn:
            if existing is None:
                new_id = contact_id or self._next_short_id("K")
                self._conn.execute(
                    """
                    INSERT INTO contacts (
                        contact_id, full_name, linkedin_url, headline, company, role_title,
                        relationship_type, opportunity_stage, tags_json, notes,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id,
                        full_name,
                        linkedin_url,
                        headline or "",
                        company or "",
                        role_title or "",
                        (relationship_type or RelationshipType.UNKNOWN).value,
                        (opportunity_stage or OpportunityStage.NONE).value,
                        json.dumps(tags or []),
                        notes or "",
                        now,
                        now,
                    ),
                )
                target_id = new_id
            else:
                target_id = existing.contact_id
                self._conn.execute(
                    """
                    UPDATE contacts SET
                        full_name = ?,
                        linkedin_url = ?,
                        headline = ?,
                        company = ?,
                        role_title = ?,
                        relationship_type = ?,
                        opportunity_stage = ?,
                        tags_json = ?,
                        notes = ?,
                        updated_at = ?
                    WHERE contact_id = ?
                    """,
                    (
                        full_name or existing.full_name,
                        linkedin_url if linkedin_url is not None else existing.linkedin_url,
                        headline if headline is not None else existing.headline,
                        company if company is not None else existing.company,
                        role_title if role_title is not None else existing.role_title,
                        (relationship_type or existing.relationship_type).value,
                        (opportunity_stage or existing.opportunity_stage).value,
                        json.dumps(tags if tags is not None else existing.tags),
                        notes if notes is not None else existing.notes,
                        now,
                        target_id,
                    ),
                )
        result = self.get_contact(target_id)
        assert result is not None
        return result

    def update_contact_briefing(
        self,
        contact_id: str,
        briefing: dict[str, Any],
        *,
        briefed_at: str | None = None,
    ) -> Contact:
        ts = briefed_at or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE contacts
                SET briefing_json = ?, briefed_at = ?, updated_at = ?
                WHERE contact_id = ?
                """,
                (json.dumps(briefing), ts, ts, contact_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Contact not found: {contact_id}")
        result = self.get_contact(contact_id)
        assert result is not None
        return result

    def touch_contact_outbound(self, contact_id: str, executed_at: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE contacts SET last_contacted_at = ?, updated_at = ? WHERE contact_id = ?",
                (executed_at, executed_at, contact_id),
            )

    # ------------------------------------------------------------------
    # Threads & Messages
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_thread(row: sqlite3.Row) -> Thread:
        return Thread(
            thread_id=row["thread_id"],
            contact_id=row["contact_id"],
            subject=row["subject"],
            unread_count=int(row["unread_count"]),
            triage_category=TriageCategory(row["triage_category"]),
            priority=Priority(row["priority"]),
            has_scheduling_intent=bool(row["has_scheduling_intent"]),
            injection_risk=bool(row["injection_risk"]),
            last_message_at=row["last_message_at"],
            last_direction=row["last_direction"],
            archived=bool(row["archived"]),
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> Message:
        return Message(
            message_id=row["message_id"],
            thread_id=row["thread_id"],
            sender_name=row["sender_name"],
            direction=row["direction"],
            body=row["body"],
            sent_at=row["sent_at"],
            injection_flags=json.loads(row["injection_flags_json"]),
            ingested_at=row["ingested_at"],
        )

    def get_thread(self, thread_id: str) -> Thread | None:
        row = self._conn.execute(
            "SELECT * FROM threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        return self._row_to_thread(row) if row else None

    def upsert_thread(
        self,
        *,
        thread_id: str,
        contact_id: str,
        subject: str,
        unread_count: int,
        triage_category: TriageCategory,
        priority: Priority,
        has_scheduling_intent: bool,
        injection_risk: bool,
        last_message_at: str,
        last_direction: str,
        now_iso: str | None = None,
    ) -> Thread:
        now = now_iso or utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO threads (
                    thread_id, contact_id, subject, unread_count, triage_category,
                    priority, has_scheduling_intent, injection_risk,
                    last_message_at, last_direction, archived, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    contact_id = excluded.contact_id,
                    subject = excluded.subject,
                    unread_count = excluded.unread_count,
                    triage_category = excluded.triage_category,
                    priority = excluded.priority,
                    has_scheduling_intent = excluded.has_scheduling_intent,
                    injection_risk = excluded.injection_risk,
                    last_message_at = excluded.last_message_at,
                    last_direction = excluded.last_direction,
                    updated_at = excluded.updated_at
                """,
                (
                    thread_id,
                    contact_id,
                    subject,
                    unread_count,
                    triage_category.value,
                    priority.value,
                    int(has_scheduling_intent),
                    int(injection_risk),
                    last_message_at,
                    last_direction,
                    now,
                ),
            )
        result = self.get_thread(thread_id)
        assert result is not None
        return result

    def list_threads(
        self,
        *,
        unread_only: bool = False,
        category: TriageCategory | None = None,
        include_archived: bool = False,
        limit: int = 100,
    ) -> list[Thread]:
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("archived = 0")
        if unread_only:
            clauses.append("unread_count > 0")
        if category is not None:
            clauses.append("triage_category = ?")
            params.append(category.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"""
            SELECT * FROM threads {where}
            ORDER BY
                CASE priority
                    WHEN 'urgent' THEN 0
                    WHEN 'high' THEN 1
                    WHEN 'normal' THEN 2
                    ELSE 3
                END ASC,
                last_message_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [self._row_to_thread(r) for r in rows]

    def archive_thread(self, thread_id: str, *, archived: bool = True) -> Thread:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE threads SET archived = ?, updated_at = ? WHERE thread_id = ?",
                (int(archived), utc_now_iso(), thread_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Thread not found: {thread_id}")
        result = self.get_thread(thread_id)
        assert result is not None
        return result

    def add_message(
        self,
        *,
        thread_id: str,
        sender_name: str,
        direction: str,
        body: str,
        sent_at: str,
        injection_flags: list[str],
        message_id: str | None = None,
        now_iso: str | None = None,
    ) -> bool:
        """Insert a message if not already present. Returns True if inserted."""
        msg_id = message_id or f"msg-{uuid.uuid4().hex[:12]}"
        now = now_iso or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO messages (
                    message_id, thread_id, sender_name, direction, body,
                    sent_at, injection_flags_json, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg_id,
                    thread_id,
                    sender_name,
                    direction,
                    body,
                    sent_at,
                    json.dumps(injection_flags),
                    now,
                ),
            )
            return cur.rowcount > 0

    def list_messages(self, thread_id: str) -> list[Message]:
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE thread_id = ? ORDER BY sent_at ASC, ingested_at ASC",
            (thread_id,),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    def last_inbound_at(self, contact_id: str) -> str | None:
        row = self._conn.execute(
            """
            SELECT MAX(m.sent_at) AS latest
            FROM messages m
            JOIN threads t ON t.thread_id = m.thread_id
            WHERE t.contact_id = ? AND m.direction = 'inbound'
            """,
            (contact_id,),
        ).fetchone()
        return str(row["latest"]) if row and row["latest"] else None

    # ------------------------------------------------------------------
    # Draft Actions
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> DraftAction:
        return DraftAction(
            action_id=row["action_id"],
            action_type=ActionType(row["action_type"]),
            status=ActionStatus(row["status"]),
            contact_id=row["contact_id"],
            thread_id=row["thread_id"],
            target_ref=row["target_ref"],
            payload=json.loads(row["payload_json"]),
            rationale=row["rationale"],
            approval_note=row["approval_note"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            approved_at=row["approved_at"],
            executed_at=row["executed_at"],
            execution_step_ref=row["execution_step_ref"],
            failure_reason=row["failure_reason"],
            retry_count=int(row["retry_count"] or 0),
            max_retries=int(row["max_retries"] or 3),
            next_retry_at=row["next_retry_at"],
            retry_expires_at=row["retry_expires_at"],
        )

    def create_draft(
        self,
        *,
        action_type: ActionType,
        contact_id: str | None,
        thread_id: str | None,
        target_ref: str,
        payload: dict[str, Any],
        rationale: str = "",
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        with self._conn:
            action_id = self._next_short_id("D")
            self._conn.execute(
                """
                INSERT INTO draft_actions (
                    action_id, action_type, status, contact_id, thread_id,
                    target_ref, payload_json, rationale, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    action_type.value,
                    ActionStatus.PENDING_APPROVAL.value,
                    contact_id,
                    thread_id,
                    target_ref,
                    json.dumps(payload),
                    rationale,
                    now,
                    now,
                ),
            )
        result = self.get_draft(action_id)
        assert result is not None
        return result

    def get_draft(self, action_id: str) -> DraftAction | None:
        row = self._conn.execute(
            "SELECT * FROM draft_actions WHERE action_id = ?",
            (action_id,),
        ).fetchone()
        return self._row_to_draft(row) if row else None

    def list_drafts(
        self,
        *,
        status: ActionStatus | None = None,
        limit: int = 100,
    ) -> list[DraftAction]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM draft_actions WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status.value, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM draft_actions ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def update_draft_payload(
        self,
        action_id: str,
        payload: dict[str, Any],
        *,
        reset_to_pending: bool = True,
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        with self._conn:
            if reset_to_pending:
                cur = self._conn.execute(
                    """
                    UPDATE draft_actions
                    SET payload_json = ?, status = ?, approved_at = NULL,
                        retry_count = 0, next_retry_at = NULL, retry_expires_at = NULL,
                        updated_at = ?
                    WHERE action_id = ?
                    """,
                    (json.dumps(payload), ActionStatus.PENDING_APPROVAL.value, now, action_id),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE draft_actions SET payload_json = ?, updated_at = ? WHERE action_id = ?",
                    (json.dumps(payload), now, action_id),
                )
            if cur.rowcount == 0:
                raise KeyError(f"Draft not found: {action_id}")
        result = self.get_draft(action_id)
        assert result is not None
        return result

    def update_draft_status(
        self,
        action_id: str,
        status: ActionStatus,
        *,
        approval_note: str | None = None,
        approved_at: str | None = None,
        executed_at: str | None = None,
        execution_step_ref: str | None = None,
        failure_reason: str | None = None,
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        existing = self.get_draft(action_id)
        if existing is None:
            raise KeyError(f"Draft not found: {action_id}")
        with self._conn:
            self._conn.execute(
                """
                UPDATE draft_actions SET
                    status = ?,
                    approval_note = ?,
                    approved_at = ?,
                    executed_at = ?,
                    execution_step_ref = ?,
                    failure_reason = ?,
                    updated_at = ?
                WHERE action_id = ?
                """,
                (
                    status.value,
                    approval_note if approval_note is not None else existing.approval_note,
                    approved_at if approved_at is not None else existing.approved_at,
                    executed_at if executed_at is not None else existing.executed_at,
                    execution_step_ref if execution_step_ref is not None else existing.execution_step_ref,
                    failure_reason if failure_reason is not None else existing.failure_reason,
                    now,
                    action_id,
                ),
            )
        result = self.get_draft(action_id)
        assert result is not None
        return result

    def list_due_retries(self, *, now_iso: str | None = None) -> list[DraftAction]:
        now = now_iso or utc_now_iso()
        rows = self._conn.execute(
            """
            SELECT * FROM draft_actions
            WHERE status = 'retry_pending'
              AND (next_retry_at IS NULL OR next_retry_at <= ?)
            ORDER BY next_retry_at ASC, created_at ASC
            """,
            (now,),
        ).fetchall()
        return [self._row_to_draft(r) for r in rows]

    def schedule_draft_retry(
        self,
        action_id: str,
        *,
        retry_count: int,
        next_retry_at: str,
        retry_expires_at: str,
        reason: str,
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE draft_actions
                SET status = ?, retry_count = ?, next_retry_at = ?,
                    retry_expires_at = ?, failure_reason = ?, updated_at = ?
                WHERE action_id = ?
                """,
                (
                    ActionStatus.RETRY_PENDING.value,
                    retry_count,
                    next_retry_at,
                    retry_expires_at,
                    reason,
                    now,
                    action_id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Draft not found: {action_id}")
        result = self.get_draft(action_id)
        assert result is not None
        return result

    def count_executed_actions(
        self,
        action_types: Iterable[ActionType],
        *,
        since_iso: str,
    ) -> int:
        types = [t.value for t in action_types]
        if not types:
            return 0
        placeholders = ",".join("?" for _ in types)
        row = self._conn.execute(
            f"""
            SELECT COUNT(*) AS cnt
            FROM draft_actions
            WHERE status = 'executed'
              AND action_type IN ({placeholders})
              AND executed_at >= ?
            """,
            [*types, since_iso],
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def last_outbound_to_contact(self, contact_id: str) -> str | None:
        row = self._conn.execute(
            """
            SELECT MAX(executed_at) AS latest
            FROM draft_actions
            WHERE contact_id = ?
              AND status = 'executed'
              AND action_type IN ('reply', 'new_message')
            """,
            (contact_id,),
        ).fetchone()
        return str(row["latest"]) if row and row["latest"] else None

    # ------------------------------------------------------------------
    # Follow-ups
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_followup(row: sqlite3.Row) -> FollowUp:
        return FollowUp(
            followup_id=row["followup_id"],
            contact_id=row["contact_id"],
            thread_id=row["thread_id"],
            due_at=row["due_at"],
            reason=row["reason"],
            status=FollowUpStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def add_followup(
        self,
        *,
        contact_id: str,
        thread_id: str | None,
        due_at: str,
        reason: str,
        now_iso: str | None = None,
    ) -> FollowUp:
        now = now_iso or utc_now_iso()
        with self._conn:
            followup_id = self._next_short_id("F")
            self._conn.execute(
                """
                INSERT INTO followups (
                    followup_id, contact_id, thread_id, due_at, reason, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    followup_id,
                    contact_id,
                    thread_id,
                    due_at,
                    reason,
                    FollowUpStatus.OPEN.value,
                    now,
                    now,
                ),
            )
        result = self.get_followup(followup_id)
        assert result is not None
        return result

    def get_followup(self, followup_id: str) -> FollowUp | None:
        row = self._conn.execute(
            "SELECT * FROM followups WHERE followup_id = ?",
            (followup_id,),
        ).fetchone()
        return self._row_to_followup(row) if row else None

    def list_followups(self, *, status: FollowUpStatus | None = None) -> list[FollowUp]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM followups WHERE status = ? ORDER BY due_at ASC",
                (status.value,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM followups ORDER BY due_at ASC").fetchall()
        return [self._row_to_followup(r) for r in rows]

    def list_due_followups(self, *, now_iso: str | None = None) -> list[FollowUp]:
        now = now_iso or utc_now_iso()
        rows = self._conn.execute(
            """
            SELECT * FROM followups
            WHERE status IN ('open', 'snoozed') AND due_at <= ?
            ORDER BY due_at ASC
            """,
            (now,),
        ).fetchall()
        return [self._row_to_followup(r) for r in rows]

    def update_followup(
        self,
        followup_id: str,
        *,
        status: FollowUpStatus | None = None,
        due_at: str | None = None,
        now_iso: str | None = None,
    ) -> FollowUp:
        existing = self.get_followup(followup_id)
        if existing is None:
            raise KeyError(f"Follow-up not found: {followup_id}")
        now = now_iso or utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE followups SET status = ?, due_at = ?, updated_at = ?
                WHERE followup_id = ?
                """,
                (
                    (status or existing.status).value,
                    due_at if due_at is not None else existing.due_at,
                    now,
                    followup_id,
                ),
            )
        result = self.get_followup(followup_id)
        assert result is not None
        return result

    # ------------------------------------------------------------------
    # Connection Requests
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_connection(row: sqlite3.Row) -> ConnectionRequest:
        return ConnectionRequest(
            request_id=row["request_id"],
            direction=row["direction"],
            contact_id=row["contact_id"],
            note=row["note"],
            triage_category=TriageCategory(row["triage_category"]),
            priority=Priority(row["priority"]),
            status=ConnectionStatus(row["status"]),
            received_at=row["received_at"],
            updated_at=row["updated_at"],
        )

    def get_connection_request(self, request_id: str) -> ConnectionRequest | None:
        row = self._conn.execute(
            "SELECT * FROM connection_requests WHERE request_id = ?",
            (request_id,),
        ).fetchone()
        return self._row_to_connection(row) if row else None

    def upsert_connection_request(
        self,
        *,
        request_id: str | None,
        direction: str,
        contact_id: str,
        note: str,
        triage_category: TriageCategory,
        priority: Priority,
        received_at: str,
        status: ConnectionStatus = ConnectionStatus.PENDING,
        now_iso: str | None = None,
    ) -> ConnectionRequest:
        now = now_iso or utc_now_iso()
        with self._conn:
            req_id = request_id or self._next_short_id("C")
            self._conn.execute(
                """
                INSERT INTO connection_requests (
                    request_id, direction, contact_id, note, triage_category,
                    priority, status, received_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_id) DO UPDATE SET
                    note = excluded.note,
                    triage_category = excluded.triage_category,
                    priority = excluded.priority,
                    updated_at = excluded.updated_at
                """,
                (
                    req_id,
                    direction,
                    contact_id,
                    note,
                    triage_category.value,
                    priority.value,
                    status.value,
                    received_at,
                    now,
                ),
            )
        result = self.get_connection_request(req_id)
        assert result is not None
        return result

    def list_connection_requests(
        self, *, status: ConnectionStatus | None = None
    ) -> list[ConnectionRequest]:
        if status is not None:
            rows = self._conn.execute(
                """
                SELECT * FROM connection_requests WHERE status = ?
                ORDER BY
                    CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END ASC,
                    received_at DESC
                """,
                (status.value,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM connection_requests ORDER BY received_at DESC"
            ).fetchall()
        return [self._row_to_connection(r) for r in rows]

    def update_connection_status(
        self,
        request_id: str,
        status: ConnectionStatus,
        *,
        now_iso: str | None = None,
    ) -> ConnectionRequest:
        now = now_iso or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE connection_requests SET status = ?, updated_at = ? WHERE request_id = ?",
                (status.value, now, request_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Connection request not found: {request_id}")
        result = self.get_connection_request(request_id)
        assert result is not None
        return result

    # ------------------------------------------------------------------
    # Post Drafts
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_post(row: sqlite3.Row) -> PostDraft:
        return PostDraft(
            post_id=row["post_id"],
            title=row["title"],
            body=row["body"],
            post_format=PostFormat(row["post_format"]),
            slides=json.loads(row["slides_json"]),
            hashtags=json.loads(row["hashtags_json"]),
            status=PostStatus(row["status"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def create_post_draft(
        self,
        *,
        title: str,
        body: str,
        post_format: PostFormat = PostFormat.TEXT,
        slides: list[dict[str, Any]] | None = None,
        hashtags: list[str] | None = None,
        now_iso: str | None = None,
    ) -> PostDraft:
        now = now_iso or utc_now_iso()
        with self._conn:
            post_id = self._next_short_id("P")
            self._conn.execute(
                """
                INSERT INTO post_drafts (
                    post_id, title, body, post_format, slides_json, hashtags_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    post_id,
                    title,
                    body,
                    post_format.value,
                    json.dumps(slides or []),
                    json.dumps(hashtags or []),
                    PostStatus.DRAFT.value,
                    now,
                    now,
                ),
            )
        result = self.get_post_draft(post_id)
        assert result is not None
        return result

    def get_post_draft(self, post_id: str) -> PostDraft | None:
        row = self._conn.execute(
            "SELECT * FROM post_drafts WHERE post_id = ?",
            (post_id,),
        ).fetchone()
        return self._row_to_post(row) if row else None

    def list_post_drafts(self, *, status: PostStatus | None = None) -> list[PostDraft]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM post_drafts WHERE status = ? ORDER BY created_at DESC",
                (status.value,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM post_drafts ORDER BY created_at DESC"
            ).fetchall()
        return [self._row_to_post(r) for r in rows]

    def update_post_status(
        self,
        post_id: str,
        status: PostStatus,
        *,
        now_iso: str | None = None,
    ) -> PostDraft:
        now = now_iso or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE post_drafts SET status = ?, updated_at = ? WHERE post_id = ?",
                (status.value, now, post_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Post draft not found: {post_id}")
        result = self.get_post_draft(post_id)
        assert result is not None
        return result

    # ------------------------------------------------------------------
    # Audit Log
    # ------------------------------------------------------------------

    def record_audit(
        self,
        event_type: str,
        entity_type: str,
        entity_id: str,
        details: dict[str, Any] | None = None,
        *,
        now_iso: str | None = None,
    ) -> AuditEvent:
        now = now_iso or utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO audit_log (event_type, entity_type, entity_id, details_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (event_type, entity_type, entity_id, json.dumps(details or {}), now),
            )
            event_id = int(cur.lastrowid)
        return AuditEvent(
            event_id=event_id,
            event_type=event_type,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details or {},
            created_at=now,
        )

    def list_audit_events(self, *, limit: int = 50) -> list[AuditEvent]:
        rows = self._conn.execute(
            "SELECT * FROM audit_log ORDER BY event_id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            AuditEvent(
                event_id=int(r["event_id"]),
                event_type=r["event_type"],
                entity_type=r["entity_type"],
                entity_id=r["entity_id"],
                details=json.loads(r["details_json"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]
