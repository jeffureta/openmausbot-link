"""Canonical domain models, enums, and configuration for linkbot."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class TriageCategory(StrEnum):
    RECRUITER = "recruiter"
    OPPORTUNITY = "opportunity"
    NETWORKING = "networking"
    FOLLOW_UP = "follow_up"
    COLD_SALES = "cold_sales"
    OTHER = "other"


class Priority(StrEnum):
    URGENT = "urgent"
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class OpportunityStage(StrEnum):
    NONE = "none"
    LEAD = "lead"
    SCREENING = "screening"
    INTERVIEW = "interview"
    OFFER = "offer"
    CLOSED = "closed"


class RelationshipType(StrEnum):
    RECRUITER = "recruiter"
    HIRING_MANAGER = "hiring_manager"
    PEER = "peer"
    REFERRAL = "referral"
    CLIENT = "client"
    SALES = "sales"
    UNKNOWN = "unknown"


class ActionType(StrEnum):
    REPLY = "reply"
    NEW_MESSAGE = "new_message"
    CONNECTION_ACCEPT = "connection_accept"
    CONNECTION_IGNORE = "connection_ignore"
    CONNECTION_REQUEST = "connection_request"
    POST_PUBLISH = "post_publish"


class ActionStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    RETRY_PENDING = "retry_pending"
    REJECTED = "rejected"
    EXECUTED = "executed"
    FAILED = "failed"
    EXPIRED = "expired"


class BrowserHealthStatus(StrEnum):
    READY = "ready"
    DEGRADED = "degraded"
    BLOCKED = "blocked"


class FollowUpStatus(StrEnum):
    OPEN = "open"
    SNOOZED = "snoozed"
    DONE = "done"
    CANCELLED = "cancelled"


class ConnectionStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    IGNORED = "ignored"
    SENT = "sent"


class PostFormat(StrEnum):
    TEXT = "text"
    CAROUSEL = "carousel"


class PostStatus(StrEnum):
    DRAFT = "draft"
    PREVIEWED = "previewed"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    PUBLISHED = "published"


@dataclass(frozen=True)
class RateLimitConfig:
    """Rolling rate limits and recipient cooldowns for outbound LinkedIn actions."""

    max_messages_per_day: int = 15
    max_messages_per_hour: int = 5
    max_connections_per_day: int = 10
    max_posts_per_day: int = 2
    recipient_cooldown_hours: int = 12


@dataclass(frozen=True)
class ProfileBriefing:
    """Cached profile research summary for a LinkedIn contact."""

    current_role: str
    company: str
    summary: str
    recent_topics: list[str] = field(default_factory=list)
    mutual_context: str = ""
    briefed_at: str = ""


@dataclass(frozen=True)
class Contact:
    """LinkedIn contact tracked in the career mini-CRM."""

    contact_id: str
    full_name: str
    linkedin_url: str | None
    headline: str
    company: str
    role_title: str
    relationship_type: RelationshipType
    opportunity_stage: OpportunityStage
    tags: list[str]
    notes: str
    briefing: dict[str, Any] | None
    briefed_at: str | None
    last_contacted_at: str | None
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Thread:
    """LinkedIn messaging thread linked to a Contact."""

    thread_id: str
    contact_id: str
    subject: str
    unread_count: int
    triage_category: TriageCategory
    priority: Priority
    has_scheduling_intent: bool
    injection_risk: bool
    last_message_at: str
    last_direction: str
    archived: bool
    updated_at: str


@dataclass(frozen=True)
class Message:
    """Individual inbound or outbound message within a Thread."""

    message_id: str
    thread_id: str
    sender_name: str
    direction: str
    body: str
    sent_at: str
    injection_flags: list[str]
    ingested_at: str


@dataclass(frozen=True)
class TriageResult:
    """Deterministic classification output for a thread or connection request."""

    category: TriageCategory
    priority: Priority
    score: int
    reasons: list[str]
    has_scheduling_intent: bool
    injection_risk: bool
    injection_flags: list[str]


@dataclass(frozen=True)
class DraftAction:
    """Approval-gated outbound action queued for user review."""

    action_id: str
    action_type: ActionType
    status: ActionStatus
    contact_id: str | None
    thread_id: str | None
    target_ref: str
    payload: dict[str, Any]
    rationale: str
    approval_note: str
    created_at: str
    updated_at: str
    approved_at: str | None
    executed_at: str | None
    execution_step_ref: str | None
    failure_reason: str | None
    retry_count: int = 0
    max_retries: int = 3
    next_retry_at: str | None = None
    retry_expires_at: str | None = None


@dataclass(frozen=True)
class BrowserPreflightResult:
    """Read-only diagnostic verdict before launching agent-browser."""

    status: BrowserHealthStatus
    available_ram_mb: int | None
    memory_pressure: str
    browser_engine_ready: bool
    stale_browser_processes: int
    reasons: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    checked_at: str = ""


@dataclass(frozen=True)
class AuthorizationReceipt:
    """Verification receipt emitted right before executing an approved action."""

    action_id: str
    action_type: ActionType
    target_ref: str
    verified_payload: dict[str, Any]
    remaining_budgets: dict[str, int]
    authorized_at: str


@dataclass(frozen=True)
class FollowUp:
    """Scheduled follow-up reminder tied to a Contact."""

    followup_id: str
    contact_id: str
    thread_id: str | None
    due_at: str
    reason: str
    status: FollowUpStatus
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ConnectionRequest:
    """Inbound or outbound LinkedIn connection invitation."""

    request_id: str
    direction: str
    contact_id: str
    note: str
    triage_category: TriageCategory
    priority: Priority
    status: ConnectionStatus
    received_at: str
    updated_at: str


@dataclass(frozen=True)
class PostDraft:
    """LinkedIn post or document carousel draft."""

    post_id: str
    title: str
    body: str
    post_format: PostFormat
    slides: list[dict[str, Any]]
    hashtags: list[str]
    status: PostStatus
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class AuditEvent:
    """Append-only audit log entry."""

    event_id: int
    event_type: str
    entity_type: str
    entity_id: str
    details: dict[str, Any]
    created_at: str
