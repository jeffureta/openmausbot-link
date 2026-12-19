import unittest

from linkbot.guardrails import ApprovalRequiredError
from linkbot.models import (
    ActionStatus,
    ActionType,
    ConnectionStatus,
    FollowUpStatus,
    PostFormat,
    PostStatus,
    Priority,
    TriageCategory,
)
from linkbot.service import LinkService
from linkbot.store import LinkStore


class TestLinkService(unittest.TestCase):
    def setUp(self) -> None:
        self.store = LinkStore(":memory:")
        self.service = LinkService(self.store)

    def tearDown(self) -> None:
        self.store.close()

    def test_end_to_end_inbox_triage_draft_approval_and_execution(self) -> None:
        result = self.service.ingest_thread_snapshot(
            thread_id="th-rec-1",
            contact_name="Taylor Brooks",
            linkedin_url="https://www.linkedin.com/in/taylor-brooks/",
            headline="Senior Tech Recruiter at CloudScale",
            subject="Staff Engineer Interview",
            unread_count=1,
            messages=[
                {
                    "sender_name": "Taylor Brooks",
                    "direction": "inbound",
                    "body": "Hi! Can we schedule a 30-min interview on Tuesday?",
                    "sent_at": "2026-12-04T08:00:00Z",
                }
            ],
        )
        self.assertEqual(result["triage"]["category"], TriageCategory.RECRUITER.value)
        self.assertEqual(result["triage"]["priority"], Priority.URGENT.value)
        self.assertTrue(result["triage"]["has_scheduling_intent"])

        draft = self.service.create_draft(
            action_type=ActionType.REPLY,
            contact_id=result["contact"]["contact_id"],
            thread_id="th-rec-1",
            target_ref="th-rec-1",
            payload={"text": "Hi Taylor, happy to chat Tuesday at 14:00 UK time."},
            rationale="Respond to urgent interview request",
        )
        self.assertEqual(draft.action_id, "D-001")

        with self.assertRaises(ApprovalRequiredError):
            self.service.authorize_draft("D-001", now_iso="2026-12-04T08:10:00Z")

        approved = self.service.approve_draft("D-001", note="ok to send", now_iso="2026-12-04T08:11:00Z")
        self.assertEqual(approved.status, ActionStatus.APPROVED)

        receipt = self.service.authorize_draft("D-001", now_iso="2026-12-04T08:12:00Z")
        self.assertEqual(receipt.action_id, "D-001")

        executed = self.service.mark_executed(
            "D-001", step_ref="step 12", now_iso="2026-12-04T08:13:00Z"
        )
        self.assertEqual(executed.status, ActionStatus.EXECUTED)
        contact = self.store.get_contact(result["contact"]["contact_id"])
        assert contact is not None
        self.assertEqual(contact.last_contacted_at, "2026-12-04T08:13:00Z")

    def test_profile_briefing_cache_ttl(self) -> None:
        c = self.store.upsert_contact(
            full_name="Samira Patel",
            linkedin_url="https://www.linkedin.com/in/samira-patel/",
        )
        self.assertTrue(self.service.needs_briefing(c.contact_id, ttl_days=7, now_iso="2026-12-04T09:00:00Z"))

        self.service.upsert_contact_briefing(
            c.contact_id,
            current_role="VP Engineering",
            company="FinCo",
            summary="Leads platform teams.",
            recent_topics=["Rust", "Platform Engineering"],
            briefed_at="2026-12-01T09:00:00Z",
        )
        self.assertFalse(self.service.needs_briefing(c.contact_id, ttl_days=7, now_iso="2026-12-04T09:00:00Z"))
        self.assertTrue(self.service.needs_briefing(c.contact_id, ttl_days=7, now_iso="2026-12-10T09:00:00Z"))

    def test_followups_connections_posts_and_watch_digest_quiet_vs_alert(self) -> None:
        # Cold sales unread should NOT trigger afternoon watch alert
        self.service.ingest_thread_snapshot(
            thread_id="th-sales",
            contact_name="Blake Sales",
            headline="Growth Lead",
            subject="Demo",
            unread_count=1,
            messages=[
                {
                    "sender_name": "Blake Sales",
                    "direction": "inbound",
                    "body": "Book a 15-min demo to scale your pipeline!",
                    "sent_at": "2026-12-04T10:00:00Z",
                }
            ],
        )
        watch_quiet = self.service.build_digest(mode="watch", now_iso="2026-12-04T17:30:00Z")
        self.assertFalse(watch_quiet["has_important_updates"])

        # Add due follow-up -> afternoon watch must alert
        c = self.store.upsert_contact(full_name="Priya Nair")
        fu = self.service.add_followup(
            contact_id=c.contact_id,
            thread_id=None,
            due_at="2026-12-04T16:00:00Z",
            reason="Send portfolio link",
        )
        watch_alert = self.service.build_digest(mode="watch", now_iso="2026-12-04T17:30:00Z")
        self.assertTrue(watch_alert["has_important_updates"])

        snoozed = self.service.snooze_followup(fu.followup_id, due_at="2026-12-05T09:00:00Z")
        self.assertEqual(snoozed.status, FollowUpStatus.SNOOZED)
        done = self.service.complete_followup(fu.followup_id)
        self.assertEqual(done.status, FollowUpStatus.DONE)

        # Connection queue & execute
        conn = self.service.ingest_connection_request(
            sender_name="Hannah Kim",
            headline="Engineering Recruiter",
            note="Let's connect!",
            received_at="2026-12-04T08:00:00Z",
        )
        d_conn = self.service.queue_connection_action(
            request_id=conn.request_id, action_type=ActionType.CONNECTION_ACCEPT
        )
        self.service.approve_draft(d_conn.action_id)
        self.service.mark_executed(d_conn.action_id, step_ref="step 2")
        updated_conn = self.store.get_connection_request(conn.request_id)
        assert updated_conn is not None
        self.assertEqual(updated_conn.status, ConnectionStatus.ACCEPTED)

        # Post create -> queue publish -> execute
        post = self.service.create_post_draft(
            title="TDD for AI Agents",
            body="Keep tests fast and deterministic.",
            post_format=PostFormat.TEXT,
            hashtags=["#tdd"],
        )
        d_post = self.service.queue_post_publish(post.post_id)
        self.service.approve_draft(d_post.action_id)
        self.service.mark_executed(d_post.action_id, step_ref="step 9")
        updated_post = self.store.get_post_draft(post.post_id)
        assert updated_post is not None
        self.assertEqual(updated_post.status, PostStatus.PUBLISHED)

    def test_mark_retry_pending_backoff_and_exhaustion(self) -> None:
        contact = self.store.upsert_contact(full_name="Morgan Lee")
        draft = self.service.create_draft(
            action_type=ActionType.REPLY,
            contact_id=contact.contact_id,
            target_ref="th-retry",
            payload={"text": "Thanks Morgan!"},
        )
        self.service.approve_draft(draft.action_id, now_iso="2026-12-19T08:00:00Z")

        r1 = self.service.mark_retry_pending(
            draft.action_id, reason="browser interrupted", now_iso="2026-12-19T08:05:00Z"
        )
        self.assertEqual(r1.status, ActionStatus.RETRY_PENDING)
        self.assertEqual(r1.retry_count, 1)
        self.assertEqual(r1.next_retry_at, "2026-12-19T08:20:00Z")

        self.assertEqual(self.service.due_retries(now_iso="2026-12-19T08:15:00Z"), [])
        self.assertEqual(len(self.service.due_retries(now_iso="2026-12-19T08:25:00Z")), 1)

        r2 = self.service.mark_retry_pending(
            draft.action_id, reason="browser interrupted again", now_iso="2026-12-19T08:25:00Z"
        )
        self.assertEqual(r2.status, ActionStatus.RETRY_PENDING)
        self.assertEqual(r2.retry_count, 2)

        r3 = self.service.mark_retry_pending(
            draft.action_id, reason="third drop", now_iso="2026-12-19T09:30:00Z"
        )
        self.assertEqual(r3.status, ActionStatus.FAILED)
        self.assertEqual(r3.retry_count, 3)


if __name__ == "__main__":
    unittest.main()
