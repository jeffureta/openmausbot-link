"""Strict Draft-First approval gate, rolling rate limits, and outbound text linter."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from linkbot.models import (
    ActionStatus,
    ActionType,
    AuthorizationReceipt,
    RateLimitConfig,
)
from linkbot.store import LinkStore, utc_now_iso

_PLACEHOLDER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[(?:INSERT|NAME|DATE|TIME|COMPANY|ROLE|TBD|TODO)[^\]]*\]", re.IGNORECASE),
    re.compile(r"\{\{[^}]+\}\}"),
    re.compile(r"<(?:TBD|TODO|NAME|DATE|INSERT)[^>]*>", re.IGNORECASE),
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("linkedin_cookie", re.compile(r"\b(?:li_at|JSESSIONID)\s*=\s*\S+", re.IGNORECASE)),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{10,}")),
    ("api_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}")),
)

_MAX_LENGTH_BY_ACTION: dict[ActionType, int] = {
    ActionType.REPLY: 8000,
    ActionType.NEW_MESSAGE: 8000,
    ActionType.CONNECTION_REQUEST: 300,
    ActionType.POST_PUBLISH: 3000,
}

_MESSAGE_ACTIONS = (ActionType.REPLY, ActionType.NEW_MESSAGE)
_CONNECTION_ACTIONS = (
    ActionType.CONNECTION_ACCEPT,
    ActionType.CONNECTION_IGNORE,
    ActionType.CONNECTION_REQUEST,
)
_POST_ACTIONS = (ActionType.POST_PUBLISH,)


class GuardrailError(Exception):
    """Base error for policy/guardrail refusals (CLI exit code 2)."""


class ApprovalRequiredError(GuardrailError):
    """Raised when an outbound action is not in explicit 'approved' status."""


class RateLimitExceededError(GuardrailError):
    """Raised when rolling rate limits or per-recipient cooldowns are exceeded."""


class OutboundLintError(GuardrailError):
    """Raised when outbound text fails safety, placeholder, or length checks."""


def _parse_iso(ts: str) -> datetime:
    normalized = ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def lint_outbound_text(text: str, action_type: ActionType) -> None:
    """Validate outbound text for emptiness, placeholders, leaked secrets, and length."""
    cleaned = text.strip()
    if not cleaned:
        raise OutboundLintError("Outbound text cannot be empty.")

    for pat in _PLACEHOLDER_PATTERNS:
        match = pat.search(cleaned)
        if match:
            raise OutboundLintError(f"Unresolved placeholder detected: {match.group(0)}")

    for label, pat in _SECRET_PATTERNS:
        if pat.search(cleaned):
            raise OutboundLintError(f"Potential secret/credential leak detected ({label}).")

    max_len = _MAX_LENGTH_BY_ACTION.get(action_type)
    if max_len is not None and len(cleaned) > max_len:
        raise OutboundLintError(
            f"Text length ({len(cleaned)}) exceeds LinkedIn limit ({max_len}) for {action_type.value}."
        )


class GuardrailEngine:
    """Enforces Strict Draft-First authorization, rate limits, cooldowns, and linting."""

    def __init__(self, store: LinkStore, config: RateLimitConfig | None = None) -> None:
        self.store = store
        self.config = config or RateLimitConfig()

    def remaining_budgets(self, *, now_iso: str | None = None) -> dict[str, int]:
        now_dt = _parse_iso(now_iso or utc_now_iso())
        hour_ago = _format_iso(now_dt - timedelta(hours=1))
        day_ago = _format_iso(now_dt - timedelta(hours=24))

        msg_hour = self.store.count_executed_actions(_MESSAGE_ACTIONS, since_iso=hour_ago)
        msg_day = self.store.count_executed_actions(_MESSAGE_ACTIONS, since_iso=day_ago)
        conn_day = self.store.count_executed_actions(_CONNECTION_ACTIONS, since_iso=day_ago)
        post_day = self.store.count_executed_actions(_POST_ACTIONS, since_iso=day_ago)

        return {
            "messages_hour": max(0, self.config.max_messages_per_hour - msg_hour),
            "messages_day": max(0, self.config.max_messages_per_day - msg_day),
            "connections_day": max(0, self.config.max_connections_per_day - conn_day),
            "posts_day": max(0, self.config.max_posts_per_day - post_day),
        }

    def authorize(self, action_id: str, *, now_iso: str | None = None) -> AuthorizationReceipt:
        draft = self.store.get_draft(action_id)
        if draft is None:
            raise KeyError(f"Draft not found: {action_id}")

        now = now_iso or utc_now_iso()
        now_dt = _parse_iso(now)

        if draft.status == ActionStatus.RETRY_PENDING:
            if draft.retry_expires_at and now_dt >= _parse_iso(draft.retry_expires_at):
                raise ApprovalRequiredError(
                    f"Draft {action_id} retry window expired ({draft.retry_expires_at}). "
                    "Fresh user approval is required."
                )
        elif draft.status != ActionStatus.APPROVED:
            raise ApprovalRequiredError(
                f"Draft {action_id} is '{draft.status.value}', not 'approved'. "
                "Explicit user approval is required before execution."
            )

        # Outbound text linting for actions carrying text/note/body
        text_to_lint: str | None = None
        if draft.action_type in (ActionType.REPLY, ActionType.NEW_MESSAGE, ActionType.POST_PUBLISH):
            text_to_lint = str(draft.payload.get("text") or draft.payload.get("body") or "")
        elif draft.action_type == ActionType.CONNECTION_REQUEST:
            note = draft.payload.get("note")
            if note is not None and str(note).strip():
                text_to_lint = str(note)

        if text_to_lint is not None:
            lint_outbound_text(text_to_lint, draft.action_type)

        budgets = self.remaining_budgets(now_iso=now)
        if draft.action_type in _MESSAGE_ACTIONS:
            if budgets["messages_hour"] <= 0:
                raise RateLimitExceededError(
                    f"Hourly message limit ({self.config.max_messages_per_hour}/h) reached."
                )
            if budgets["messages_day"] <= 0:
                raise RateLimitExceededError(
                    f"Daily message limit ({self.config.max_messages_per_day}/24h) reached."
                )
            self._check_recipient_cooldown(draft.contact_id, now_dt)
        elif draft.action_type in _CONNECTION_ACTIONS:
            if budgets["connections_day"] <= 0:
                raise RateLimitExceededError(
                    f"Daily connection action limit ({self.config.max_connections_per_day}/24h) reached."
                )
        elif draft.action_type in _POST_ACTIONS:
            if budgets["posts_day"] <= 0:
                raise RateLimitExceededError(
                    f"Daily post publish limit ({self.config.max_posts_per_day}/24h) reached."
                )

        return AuthorizationReceipt(
            action_id=draft.action_id,
            action_type=draft.action_type,
            target_ref=draft.target_ref,
            verified_payload=dict(draft.payload),
            remaining_budgets=budgets,
            authorized_at=now,
        )

    def _check_recipient_cooldown(self, contact_id: str | None, now_dt: datetime) -> None:
        if not contact_id:
            return
        last_out = self.store.last_outbound_to_contact(contact_id)
        if not last_out:
            return
        last_out_dt = _parse_iso(last_out)
        cooldown_delta = timedelta(hours=self.config.recipient_cooldown_hours)
        if now_dt - last_out_dt >= cooldown_delta:
            return

        # Cooldown is waived if the contact sent a newer inbound message after our last outbound
        last_in = self.store.last_inbound_at(contact_id)
        if last_in and _parse_iso(last_in) > last_out_dt:
            return

        raise RateLimitExceededError(
            f"Recipient cooldown ({self.config.recipient_cooldown_hours}h) active for contact {contact_id}."
        )
