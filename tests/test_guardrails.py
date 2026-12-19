import unittest

from linkbot.guardrails import (
    ApprovalRequiredError,
    GuardrailEngine,
    OutboundLintError,
    RateLimitExceededError,
    lint_outbound_text,
)
from linkbot.models import (
    ActionStatus,
    ActionType,
    Priority,
    RateLimitConfig,
    TriageCategory,
)
from linkbot.store import LinkStore


class TestGuardrailEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.store = LinkStore(":memory:")
        self.config = RateLimitConfig(
            max_messages_per_day=15,
            max_messages_per_hour=5,
            max_connections_per_day=10,
            max_posts_per_day=2,
            recipient_cooldown_hours=12,
        )
        self.guardrails = GuardrailEngine(self.store, self.config)
        self.contact = self.store.upsert_contact(full_name="Jamie Chen")
        self.thread = self.store.upsert_thread(
            thread_id="th-1",
            contact_id=self.contact.contact_id,
            subject="Role",
            unread_count=1,
            triage_category=TriageCategory.RECRUITER,
            priority=Priority.HIGH,
            has_scheduling_intent=False,
            injection_risk=False,
            last_message_at="2026-12-04T08:00:00Z",
            last_direction="inbound",
        )

    def tearDown(self) -> None:
        self.store.close()

    def test_authorize_refuses_unapproved_draft(self) -> None:
        draft = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=self.contact.contact_id,
            thread_id=self.thread.thread_id,
            target_ref="th-1",
            payload={"text": "Thanks Jamie, let's connect."},
        )
        with self.assertRaises(ApprovalRequiredError):
            self.guardrails.authorize(draft.action_id, now_iso="2026-12-04T09:00:00Z")

    def test_editing_approved_draft_resets_to_pending_approval(self) -> None:
        draft = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=self.contact.contact_id,
            thread_id=self.thread.thread_id,
            target_ref="th-1",
            payload={"text": "Initial reply."},
        )
        self.store.update_draft_status(
            draft.action_id, ActionStatus.APPROVED, approved_at="2026-12-04T08:30:00Z"
        )
        edited = self.store.update_draft_payload(
            draft.action_id, {"text": "Updated reply."}, reset_to_pending=True
        )
        self.assertEqual(edited.status, ActionStatus.PENDING_APPROVAL)
        with self.assertRaises(ApprovalRequiredError):
            self.guardrails.authorize(draft.action_id, now_iso="2026-12-04T09:00:00Z")

    def test_lint_outbound_text_rejects_empty_placeholders_secrets_and_overflow(self) -> None:
        with self.assertRaises(OutboundLintError):
            lint_outbound_text("   ", ActionType.REPLY)

        for bad in (
            "Hi [INSERT NAME], let's chat",
            "Meet on {{date}}?",
            "Status is <TBD>",
            "Cookie " + "li_" + "at=AQEDAReallyLongSecretToken12345",
            "Token " + "ghp" + "_1234567890abcdef1234567890abcdef",
            "Key " + "sk-" + "proj-abcdef1234567890",
        ):
            with self.assertRaises(OutboundLintError, msg=bad):
                lint_outbound_text(bad, ActionType.REPLY)

        with self.assertRaises(OutboundLintError):
            lint_outbound_text("x" * 301, ActionType.CONNECTION_REQUEST)

        with self.assertRaises(OutboundLintError):
            lint_outbound_text("x" * 3001, ActionType.POST_PUBLISH)

        with self.assertRaises(OutboundLintError):
            lint_outbound_text("x" * 8001, ActionType.REPLY)

    def test_hourly_and_daily_message_rate_limits(self) -> None:
        # Execute 5 messages within the last hour -> 6th must fail
        for i in range(5):
            other = self.store.upsert_contact(full_name=f"Contact {i}")
            d = self.store.create_draft(
                action_type=ActionType.NEW_MESSAGE,
                contact_id=other.contact_id,
                thread_id=None,
                target_ref=f"target-{i}",
                payload={"text": f"Hello {i}"},
                now_iso="2026-12-04T08:10:00Z",
            )
            self.store.update_draft_status(
                d.action_id, ActionStatus.APPROVED, approved_at="2026-12-04T08:11:00Z"
            )
            self.store.update_draft_status(
                d.action_id, ActionStatus.EXECUTED, executed_at=f"2026-12-04T08:1{i}:00Z"
            )

        sixth = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=self.contact.contact_id,
            thread_id=self.thread.thread_id,
            target_ref="th-1",
            payload={"text": "Sixth message in one hour"},
        )
        self.store.update_draft_status(
            sixth.action_id, ActionStatus.APPROVED, approved_at="2026-12-04T08:50:00Z"
        )
        with self.assertRaises(RateLimitExceededError):
            self.guardrails.authorize(sixth.action_id, now_iso="2026-12-04T08:55:00Z")

    def test_recipient_cooldown_blocks_unprompted_followup_but_allows_new_inbound_reply(self) -> None:
        # First outbound sent at 08:00Z
        d1 = self.store.create_draft(
            action_type=ActionType.NEW_MESSAGE,
            contact_id=self.contact.contact_id,
            thread_id=self.thread.thread_id,
            target_ref="th-1",
            payload={"text": "First message"},
        )
        self.store.update_draft_status(
            d1.action_id, ActionStatus.APPROVED, approved_at="2026-12-04T07:59:00Z"
        )
        self.store.update_draft_status(
            d1.action_id, ActionStatus.EXECUTED, executed_at="2026-12-04T08:20:00Z"
        )

        # Second outbound at 09:00Z without newer inbound -> blocked by 12h cooldown
        d2 = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=self.contact.contact_id,
            thread_id=self.thread.thread_id,
            target_ref="th-1",
            payload={"text": "Double text"},
        )
        self.store.update_draft_status(
            d2.action_id, ActionStatus.APPROVED, approved_at="2026-12-04T08:55:00Z"
        )
        with self.assertRaises(RateLimitExceededError):
            self.guardrails.authorize(d2.action_id, now_iso="2026-12-04T09:00:00Z")

        # Newer inbound message arrives at 09:05Z -> reply at 09:10Z is allowed
        self.store.add_message(
            thread_id=self.thread.thread_id,
            sender_name="Jamie Chen",
            direction="inbound",
            body="Yes, 2pm works!",
            sent_at="2026-12-04T09:05:00Z",
            injection_flags=[],
        )
        receipt = self.guardrails.authorize(d2.action_id, now_iso="2026-12-04T09:10:00Z")
        self.assertEqual(receipt.action_id, d2.action_id)
        self.assertEqual(receipt.remaining_budgets["messages_hour"], 4)
        self.assertEqual(receipt.remaining_budgets["messages_day"], 14)

    def test_authorize_allows_non_expired_retry_pending_and_blocks_expired(self) -> None:
        draft = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=self.contact.contact_id,
            thread_id=self.thread.thread_id,
            target_ref="th-1",
            payload={"text": "Retry me cleanly."},
        )
        self.store.schedule_draft_retry(
            draft.action_id,
            retry_count=1,
            next_retry_at="2026-12-04T09:15:00Z",
            retry_expires_at="2026-12-05T09:00:00Z",
            reason="transient drop",
            now_iso="2026-12-04T09:00:00Z",
        )
        receipt = self.guardrails.authorize(draft.action_id, now_iso="2026-12-04T09:20:00Z")
        self.assertEqual(receipt.action_id, draft.action_id)

        with self.assertRaises(ApprovalRequiredError):
            self.guardrails.authorize(draft.action_id, now_iso="2026-12-05T10:00:00Z")


if __name__ == "__main__":
    unittest.main()
