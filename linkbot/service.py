"""Application service façade coordinating store, triage, guardrails, and content."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any

from linkbot.browser_health import BrowserHealthChecker
from linkbot.content import ContentEngine, ContentValidationResult
from linkbot.guardrails import GuardrailEngine, OutboundLintError, lint_outbound_text
from linkbot.models import (
    ActionStatus,
    ActionType,
    AuthorizationReceipt,
    BrowserHealthStatus,
    BrowserPreflightResult,
    ConnectionRequest,
    ConnectionStatus,
    Contact,
    DraftAction,
    FollowUp,
    FollowUpStatus,
    OpportunityStage,
    PostDraft,
    PostFormat,
    PostStatus,
    Priority,
    RateLimitConfig,
    RelationshipType,
    Thread,
    TriageCategory,
)
from linkbot.store import LinkStore, utc_now_iso
from linkbot.triage import TriageEngine


def _parse_iso(ts: str) -> datetime:
    normalized = ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _infer_relationship(category: TriageCategory) -> RelationshipType:
    if category == TriageCategory.RECRUITER:
        return RelationshipType.RECRUITER
    if category == TriageCategory.OPPORTUNITY:
        return RelationshipType.HIRING_MANAGER
    if category == TriageCategory.COLD_SALES:
        return RelationshipType.SALES
    if category == TriageCategory.NETWORKING:
        return RelationshipType.PEER
    return RelationshipType.UNKNOWN


class LinkService:
    """High-level coordinator for all 6 LinkBot workflows."""

    def __init__(
        self,
        store: LinkStore,
        *,
        rate_limits: RateLimitConfig | None = None,
    ) -> None:
        self.store = store
        self.triage = TriageEngine()
        self.guardrails = GuardrailEngine(store, rate_limits)
        self.content = ContentEngine()
        self.browser_health = BrowserHealthChecker()

    # ------------------------------------------------------------------
    # Browser Health & Preflight
    # ------------------------------------------------------------------

    def browser_preflight(self, *, now_iso: str | None = None) -> BrowserPreflightResult:
        result = self.browser_health.preflight(now_iso=now_iso)
        if result.status == BrowserHealthStatus.BLOCKED:
            self.store.record_audit(
                "browser_preflight_blocked",
                "browser",
                "agent-browser",
                {
                    "available_ram_mb": result.available_ram_mb,
                    "memory_pressure": result.memory_pressure,
                    "reasons": result.reasons,
                },
                now_iso=result.checked_at,
            )
        return result

    # ------------------------------------------------------------------
    # Status & Digests
    # ------------------------------------------------------------------

    def status(self, *, now_iso: str | None = None) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        unread = self.store.list_threads(unread_only=True)
        urgent_high = [
            t for t in unread if t.priority in (Priority.URGENT, Priority.HIGH)
        ]
        pending_drafts = self.store.list_drafts(status=ActionStatus.PENDING_APPROVAL)
        approved_drafts = self.store.list_drafts(status=ActionStatus.APPROVED)
        retry_pending = self.store.list_drafts(status=ActionStatus.RETRY_PENDING)
        due_retries = self.store.list_due_retries(now_iso=now)
        pending_conns = self.store.list_connection_requests(status=ConnectionStatus.PENDING)
        due_followups = self.store.list_due_followups(now_iso=now)
        return {
            "checked_at": now,
            "unread_threads": len(unread),
            "urgent_or_high_unread": len(urgent_high),
            "pending_approvals": len(pending_drafts),
            "approved_ready_to_send": len(approved_drafts),
            "retry_pending": len(retry_pending),
            "due_retries": len(due_retries),
            "pending_connections": len(pending_conns),
            "due_followups": len(due_followups),
            "budgets": self.guardrails.remaining_budgets(now_iso=now),
        }

    def build_digest(self, *, mode: str = "morning", now_iso: str | None = None) -> dict[str, Any]:
        if mode not in ("morning", "watch"):
            raise ValueError(f"Invalid digest mode: {mode}")
        now = now_iso or utc_now_iso()
        unread_threads = self.store.list_threads(unread_only=True)
        important_threads = [
            t
            for t in unread_threads
            if t.priority in (Priority.URGENT, Priority.HIGH) or t.injection_risk
        ]
        pending_drafts = self.store.list_drafts(status=ActionStatus.PENDING_APPROVAL)
        pending_conns = self.store.list_connection_requests(status=ConnectionStatus.PENDING)
        high_conns = [
            c for c in pending_conns if c.priority in (Priority.URGENT, Priority.HIGH)
        ]
        due_followups = self.store.list_due_followups(now_iso=now)
        due_retries = self.due_retries(now_iso=now)

        has_important_updates = bool(
            important_threads or due_followups or high_conns or due_retries
        )

        return {
            "mode": mode,
            "generated_at": now,
            "has_important_updates": has_important_updates,
            "summary": self.status(now_iso=now),
            "priority_threads": [self._serialize_thread_with_contact(t) for t in important_threads],
            "other_unread_threads": [
                self._serialize_thread_with_contact(t)
                for t in unread_threads
                if t not in important_threads
            ],
            "pending_drafts": [asdict(d) for d in pending_drafts],
            "due_retries": [asdict(d) for d in due_retries],
            "pending_connections": [asdict(c) for c in pending_conns],
            "due_followups": [asdict(f) for f in due_followups],
        }

    def _serialize_thread_with_contact(self, thread: Thread) -> dict[str, Any]:
        contact = self.store.get_contact(thread.contact_id)
        data = asdict(thread)
        data["contact_name"] = contact.full_name if contact else ""
        data["contact_headline"] = contact.headline if contact else ""
        data["scheduling_check_recommended"] = thread.has_scheduling_intent
        return data

    # ------------------------------------------------------------------
    # Inbox & Thread Ingestion
    # ------------------------------------------------------------------

    def ingest_thread_snapshot(
        self,
        *,
        thread_id: str,
        contact_name: str,
        messages: list[dict[str, Any]],
        linkedin_url: str | None = None,
        headline: str = "",
        company: str = "",
        subject: str = "",
        unread_count: int = 0,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        now = now_iso or utc_now_iso()
        latest_inbound = next(
            (m for m in reversed(messages) if m.get("direction", "inbound") == "inbound"),
            messages[-1] if messages else {"body": "", "sent_at": now, "direction": "inbound"},
        )
        triage = self.triage.triage_message(
            sender_name=contact_name,
            headline=headline,
            subject=subject,
            body=str(latest_inbound.get("body", "")),
        )

        existing_contact = (
            self.store.find_contact_by_url(linkedin_url)
            if linkedin_url
            else self.store.find_contact_by_name(contact_name)
        )
        stage = None
        if existing_contact is None or existing_contact.opportunity_stage == OpportunityStage.NONE:
            if triage.category in (TriageCategory.RECRUITER, TriageCategory.OPPORTUNITY):
                stage = OpportunityStage.LEAD

        rel = (
            _infer_relationship(triage.category)
            if existing_contact is None or existing_contact.relationship_type == RelationshipType.UNKNOWN
            else None
        )

        contact = self.store.upsert_contact(
            full_name=contact_name,
            linkedin_url=linkedin_url,
            headline=headline or None,
            company=company or None,
            relationship_type=rel,
            opportunity_stage=stage,
            now_iso=now,
        )

        last_msg = messages[-1] if messages else {}
        thread = self.store.upsert_thread(
            thread_id=thread_id,
            contact_id=contact.contact_id,
            subject=subject,
            unread_count=unread_count,
            triage_category=triage.category,
            priority=triage.priority,
            has_scheduling_intent=triage.has_scheduling_intent,
            injection_risk=triage.injection_risk,
            last_message_at=str(last_msg.get("sent_at") or now),
            last_direction=str(last_msg.get("direction") or "inbound"),
            now_iso=now,
        )

        inserted_count = 0
        for msg in messages:
            body = str(msg.get("body", ""))
            flags = self.triage.scan_injection(body)
            inserted = self.store.add_message(
                thread_id=thread_id,
                sender_name=str(msg.get("sender_name") or contact_name),
                direction=str(msg.get("direction") or "inbound"),
                body=body,
                sent_at=str(msg.get("sent_at") or now),
                injection_flags=flags,
                message_id=msg.get("message_id"),
                now_iso=now,
            )
            if inserted:
                inserted_count += 1

        self.store.record_audit(
            "thread_ingested",
            "thread",
            thread_id,
            {
                "category": triage.category.value,
                "priority": triage.priority.value,
                "inserted_messages": inserted_count,
                "injection_risk": triage.injection_risk,
            },
            now_iso=now,
        )

        return {
            "contact": asdict(contact),
            "thread": asdict(thread),
            "triage": asdict(triage),
            "inserted_messages": inserted_count,
        }

    # ------------------------------------------------------------------
    # Contacts & Profile Briefing Cache
    # ------------------------------------------------------------------

    def needs_briefing(
        self,
        contact_id: str,
        *,
        ttl_days: int = 7,
        now_iso: str | None = None,
    ) -> bool:
        contact = self.store.get_contact(contact_id)
        if contact is None:
            raise KeyError(f"Contact not found: {contact_id}")
        if not contact.briefed_at or not contact.briefing:
            return True
        now_dt = _parse_iso(now_iso or utc_now_iso())
        briefed_dt = _parse_iso(contact.briefed_at)
        return (now_dt - briefed_dt) >= timedelta(days=ttl_days)

    def upsert_contact_briefing(
        self,
        contact_id: str,
        *,
        current_role: str,
        company: str,
        summary: str,
        recent_topics: list[str] | None = None,
        mutual_context: str = "",
        briefed_at: str | None = None,
    ) -> Contact:
        ts = briefed_at or utc_now_iso()
        briefing_dict = {
            "current_role": current_role,
            "company": company,
            "summary": summary,
            "recent_topics": recent_topics or [],
            "mutual_context": mutual_context,
            "briefed_at": ts,
        }
        updated = self.store.update_contact_briefing(contact_id, briefing_dict, briefed_at=ts)
        self.store.record_audit("contact_briefed", "contact", contact_id, {"company": company}, now_iso=ts)
        return updated

    # ------------------------------------------------------------------
    # Draft-First Outbound Queue
    # ------------------------------------------------------------------

    def create_draft(
        self,
        *,
        action_type: ActionType,
        target_ref: str,
        payload: dict[str, Any],
        contact_id: str | None = None,
        thread_id: str | None = None,
        rationale: str = "",
        now_iso: str | None = None,
    ) -> DraftAction:
        text = payload.get("text") or payload.get("body") or payload.get("note")
        if text is not None and str(text).strip():
            lint_outbound_text(str(text), action_type)
        elif action_type in (ActionType.REPLY, ActionType.NEW_MESSAGE, ActionType.POST_PUBLISH):
            raise OutboundLintError("Draft text cannot be empty.")

        draft = self.store.create_draft(
            action_type=action_type,
            contact_id=contact_id,
            thread_id=thread_id,
            target_ref=target_ref,
            payload=payload,
            rationale=rationale,
            now_iso=now_iso,
        )
        self.store.record_audit(
            "draft_created",
            "draft_action",
            draft.action_id,
            {"action_type": action_type.value, "target_ref": target_ref},
            now_iso=now_iso,
        )
        return draft

    def edit_draft(
        self,
        action_id: str,
        *,
        payload: dict[str, Any],
        now_iso: str | None = None,
    ) -> DraftAction:
        existing = self.store.get_draft(action_id)
        if existing is None:
            raise KeyError(f"Draft not found: {action_id}")
        text = payload.get("text") or payload.get("body") or payload.get("note")
        if text is not None and str(text).strip():
            lint_outbound_text(str(text), existing.action_type)
        updated = self.store.update_draft_payload(
            action_id, payload, reset_to_pending=True, now_iso=now_iso
        )
        self.store.record_audit(
            "draft_edited",
            "draft_action",
            action_id,
            {"reset_to_pending": True},
            now_iso=now_iso,
        )
        return updated

    def approve_draft(
        self,
        action_id: str,
        *,
        note: str = "",
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        updated = self.store.update_draft_status(
            action_id,
            ActionStatus.APPROVED,
            approval_note=note,
            approved_at=now,
            now_iso=now,
        )
        self.store.record_audit(
            "draft_approved", "draft_action", action_id, {"note": note}, now_iso=now
        )
        return updated

    def reject_draft(
        self,
        action_id: str,
        *,
        reason: str = "",
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        updated = self.store.update_draft_status(
            action_id,
            ActionStatus.REJECTED,
            failure_reason=reason,
            now_iso=now,
        )
        self.store.record_audit(
            "draft_rejected", "draft_action", action_id, {"reason": reason}, now_iso=now
        )
        return updated

    def authorize_draft(
        self,
        action_id: str,
        *,
        now_iso: str | None = None,
    ) -> AuthorizationReceipt:
        receipt = self.guardrails.authorize(action_id, now_iso=now_iso)
        self.store.record_audit(
            "draft_authorized",
            "draft_action",
            action_id,
            {"action_type": receipt.action_type.value},
            now_iso=now_iso,
        )
        return receipt

    def mark_executed(
        self,
        action_id: str,
        *,
        step_ref: str = "",
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        draft = self.store.update_draft_status(
            action_id,
            ActionStatus.EXECUTED,
            executed_at=now,
            execution_step_ref=step_ref,
            now_iso=now,
        )
        if draft.contact_id and draft.action_type in (ActionType.REPLY, ActionType.NEW_MESSAGE):
            self.store.touch_contact_outbound(draft.contact_id, now)

        if draft.action_type == ActionType.CONNECTION_ACCEPT:
            self.store.update_connection_status(
                draft.target_ref, ConnectionStatus.ACCEPTED, now_iso=now
            )
        elif draft.action_type == ActionType.CONNECTION_IGNORE:
            self.store.update_connection_status(
                draft.target_ref, ConnectionStatus.IGNORED, now_iso=now
            )
        elif draft.action_type == ActionType.POST_PUBLISH:
            self.store.update_post_status(draft.target_ref, PostStatus.PUBLISHED, now_iso=now)

        self.store.record_audit(
            "draft_executed",
            "draft_action",
            action_id,
            {"step_ref": step_ref, "action_type": draft.action_type.value},
            now_iso=now,
        )
        return draft

    def mark_failed(
        self,
        action_id: str,
        *,
        reason: str,
        now_iso: str | None = None,
    ) -> DraftAction:
        now = now_iso or utc_now_iso()
        draft = self.store.update_draft_status(
            action_id,
            ActionStatus.FAILED,
            failure_reason=reason,
            now_iso=now,
        )
        self.store.record_audit(
            "draft_failed", "draft_action", action_id, {"reason": reason}, now_iso=now
        )
        return draft

    def mark_retry_pending(
        self,
        action_id: str,
        *,
        reason: str,
        now_iso: str | None = None,
    ) -> DraftAction:
        existing = self.store.get_draft(action_id)
        if existing is None:
            raise KeyError(f"Draft not found: {action_id}")
        if existing.status not in (ActionStatus.APPROVED, ActionStatus.RETRY_PENDING):
            raise ValueError(
                f"Cannot schedule retry for draft {action_id} in status '{existing.status.value}'."
            )

        now = now_iso or utc_now_iso()
        now_dt = _parse_iso(now)
        next_count = existing.retry_count + 1
        expires_at = existing.retry_expires_at
        if not expires_at:
            base_dt = _parse_iso(existing.approved_at) if existing.approved_at else now_dt
            expires_at = (base_dt + timedelta(hours=24)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        if next_count >= existing.max_retries or now_dt >= _parse_iso(expires_at):
            failed = self.store.update_draft_status(
                action_id,
                ActionStatus.FAILED,
                failure_reason=f"Retry exhausted ({next_count}/{existing.max_retries}): {reason}",
                now_iso=now,
            )
            # Ensure retry_count reflects the final failed attempt
            self.store._conn.execute(
                "UPDATE draft_actions SET retry_count = ? WHERE action_id = ?",
                (next_count, action_id),
            )
            self.store._conn.commit()
            updated = self.store.get_draft(action_id) or failed
            self.store.record_audit(
                "draft_retry_exhausted",
                "draft_action",
                action_id,
                {"retry_count": next_count, "reason": reason},
                now_iso=now,
            )
            return updated

        backoff_minutes = (15, 60, 180)[min(next_count - 1, 2)]
        next_retry_at = (now_dt + timedelta(minutes=backoff_minutes)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        scheduled = self.store.schedule_draft_retry(
            action_id,
            retry_count=next_count,
            next_retry_at=next_retry_at,
            retry_expires_at=expires_at,
            reason=reason,
            now_iso=now,
        )
        self.store.record_audit(
            "draft_retry_scheduled",
            "draft_action",
            action_id,
            {"retry_count": next_count, "next_retry_at": next_retry_at, "reason": reason},
            now_iso=now,
        )
        return scheduled

    def due_retries(self, *, now_iso: str | None = None) -> list[DraftAction]:
        now = now_iso or utc_now_iso()
        now_dt = _parse_iso(now)
        active: list[DraftAction] = []
        for draft in self.store.list_due_retries(now_iso=now):
            if draft.retry_expires_at and now_dt >= _parse_iso(draft.retry_expires_at):
                self.store.update_draft_status(
                    draft.action_id,
                    ActionStatus.FAILED,
                    failure_reason=f"Retry window expired ({draft.retry_expires_at}).",
                    now_iso=now,
                )
                self.store.record_audit(
                    "draft_retry_expired",
                    "draft_action",
                    draft.action_id,
                    {"retry_expires_at": draft.retry_expires_at},
                    now_iso=now,
                )
                continue
            active.append(draft)
        return active

    # ------------------------------------------------------------------
    # Follow-Ups
    # ------------------------------------------------------------------

    def add_followup(
        self,
        *,
        contact_id: str,
        due_at: str,
        reason: str,
        thread_id: str | None = None,
        now_iso: str | None = None,
    ) -> FollowUp:
        fu = self.store.add_followup(
            contact_id=contact_id,
            thread_id=thread_id,
            due_at=due_at,
            reason=reason,
            now_iso=now_iso,
        )
        self.store.record_audit(
            "followup_added",
            "followup",
            fu.followup_id,
            {"contact_id": contact_id, "due_at": due_at},
            now_iso=now_iso,
        )
        return fu

    def snooze_followup(
        self, followup_id: str, *, due_at: str, now_iso: str | None = None
    ) -> FollowUp:
        fu = self.store.update_followup(
            followup_id, status=FollowUpStatus.SNOOZED, due_at=due_at, now_iso=now_iso
        )
        self.store.record_audit(
            "followup_snoozed", "followup", followup_id, {"due_at": due_at}, now_iso=now_iso
        )
        return fu

    def complete_followup(self, followup_id: str, *, now_iso: str | None = None) -> FollowUp:
        fu = self.store.update_followup(
            followup_id, status=FollowUpStatus.DONE, now_iso=now_iso
        )
        self.store.record_audit("followup_completed", "followup", followup_id, {}, now_iso=now_iso)
        return fu

    # ------------------------------------------------------------------
    # Connection Requests
    # ------------------------------------------------------------------

    def ingest_connection_request(
        self,
        *,
        sender_name: str,
        headline: str = "",
        note: str = "",
        linkedin_url: str | None = None,
        request_id: str | None = None,
        direction: str = "inbound",
        received_at: str | None = None,
    ) -> ConnectionRequest:
        ts = received_at or utc_now_iso()
        triage = self.triage.triage_connection(
            sender_name=sender_name, headline=headline, note=note
        )
        contact = self.store.upsert_contact(
            full_name=sender_name,
            linkedin_url=linkedin_url,
            headline=headline or None,
            relationship_type=_infer_relationship(triage.category),
            now_iso=ts,
        )
        conn = self.store.upsert_connection_request(
            request_id=request_id,
            direction=direction,
            contact_id=contact.contact_id,
            note=note,
            triage_category=triage.category,
            priority=triage.priority,
            received_at=ts,
        )
        self.store.record_audit(
            "connection_ingested",
            "connection_request",
            conn.request_id,
            {"category": triage.category.value, "priority": triage.priority.value},
            now_iso=ts,
        )
        return conn

    def queue_connection_action(
        self,
        *,
        request_id: str,
        action_type: ActionType,
        welcome_note: str = "",
    ) -> DraftAction:
        conn = self.store.get_connection_request(request_id)
        if conn is None:
            raise KeyError(f"Connection request not found: {request_id}")
        payload: dict[str, Any] = {"request_id": request_id}
        if welcome_note:
            payload["note"] = welcome_note
        return self.create_draft(
            action_type=action_type,
            contact_id=conn.contact_id,
            target_ref=request_id,
            payload=payload,
            rationale=f"Connection action ({conn.triage_category.value})",
        )

    def queue_outbound_connection(
        self,
        *,
        contact_id: str,
        linkedin_url: str,
        note: str = "",
    ) -> DraftAction:
        if note:
            lint_outbound_text(note, ActionType.CONNECTION_REQUEST)
        return self.create_draft(
            action_type=ActionType.CONNECTION_REQUEST,
            contact_id=contact_id,
            target_ref=linkedin_url,
            payload={"note": note, "linkedin_url": linkedin_url},
            rationale="Outbound connection request with personalized intro note",
        )

    # ------------------------------------------------------------------
    # Posts & Carousels
    # ------------------------------------------------------------------

    def create_post_draft(
        self,
        *,
        title: str,
        body: str,
        post_format: PostFormat = PostFormat.TEXT,
        slides: list[dict[str, Any]] | None = None,
        hashtags: list[str] | None = None,
    ) -> PostDraft:
        post = self.store.create_post_draft(
            title=title,
            body=body,
            post_format=post_format,
            slides=slides,
            hashtags=hashtags,
        )
        self.store.record_audit("post_draft_created", "post_draft", post.post_id, {"title": title})
        return post

    def validate_post_draft(self, post_id: str) -> ContentValidationResult:
        post = self.store.get_post_draft(post_id)
        if post is None:
            raise KeyError(f"Post draft not found: {post_id}")
        return self.content.validate_post(post)

    def export_post_preview(
        self,
        post_id: str,
        *,
        account_name: str = "LinkedIn Author",
        account_handle: str = "linkedin-author",
        account_subtitle: str = "Software Engineer",
    ) -> dict[str, Any]:
        post = self.store.get_post_draft(post_id)
        if post is None:
            raise KeyError(f"Post draft not found: {post_id}")
        self.store.update_post_status(post_id, PostStatus.PREVIEWED)
        return self.content.export_social_posts_preview(
            post,
            account_name=account_name,
            account_handle=account_handle,
            account_subtitle=account_subtitle,
        )

    def queue_post_publish(self, post_id: str) -> DraftAction:
        post = self.store.get_post_draft(post_id)
        if post is None:
            raise KeyError(f"Post draft not found: {post_id}")
        validation = self.content.validate_post(post)
        if not validation.valid:
            raise OutboundLintError("; ".join(validation.errors))
        full_text = self.content.render_full_text(post)
        self.store.update_post_status(post_id, PostStatus.PENDING_APPROVAL)
        return self.create_draft(
            action_type=ActionType.POST_PUBLISH,
            target_ref=post_id,
            payload={
                "post_id": post_id,
                "title": post.title,
                "body": full_text,
                "post_format": post.post_format.value,
                "slides": post.slides,
            },
            rationale=f"Publish LinkedIn {post.post_format.value} post: {post.title}",
        )
