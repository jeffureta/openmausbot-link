import tempfile
import unittest
from pathlib import Path

from linkbot.models import (
    ActionStatus,
    ActionType,
    ConnectionStatus,
    FollowUpStatus,
    OpportunityStage,
    PostFormat,
    PostStatus,
    Priority,
    RelationshipType,
    TriageCategory,
)
from linkbot.store import LinkStore


class TestLinkStore(unittest.TestCase):
    def setUp(self) -> None:
        self.store = LinkStore(":memory:")

    def tearDown(self) -> None:
        self.store.close()

    def test_schema_initializes_tables_and_wal_on_file_db(self) -> None:
        tables = self.store.list_tables()
        expected = {
            "schema_migrations",
            "id_counters",
            "contacts",
            "threads",
            "messages",
            "draft_actions",
            "followups",
            "connection_requests",
            "post_drafts",
            "audit_log",
        }
        self.assertTrue(expected.issubset(set(tables)))

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "linkbot.db"
            file_store = LinkStore(db_path)
            try:
                mode = file_store.journal_mode()
                self.assertEqual(mode.lower(), "wal")
            finally:
                file_store.close()

    def test_contact_upsert_and_lookup_preserves_crm_fields(self) -> None:
        c1 = self.store.upsert_contact(
            full_name="Alex Rivera",
            linkedin_url="https://www.linkedin.com/in/alex-rivera-recruiter/",
            headline="Senior Tech Recruiter at Acme",
            company="Acme",
            role_title="Senior Tech Recruiter",
            relationship_type=RelationshipType.RECRUITER,
            opportunity_stage=OpportunityStage.LEAD,
            tags=["uk", "backend"],
            notes="Reached out about Staff Engineer role",
        )
        self.assertTrue(c1.contact_id.startswith("K-"))
        self.assertEqual(c1.tags, ["uk", "backend"])

        # Upsert again by linkedin_url without overwriting notes when None
        c2 = self.store.upsert_contact(
            full_name="Alex Rivera",
            linkedin_url="https://www.linkedin.com/in/alex-rivera-recruiter/",
            headline="Lead Tech Recruiter at Acme",
        )
        self.assertEqual(c2.contact_id, c1.contact_id)
        self.assertEqual(c2.headline, "Lead Tech Recruiter at Acme")
        self.assertEqual(c2.notes, "Reached out about Staff Engineer role")
        self.assertEqual(c2.opportunity_stage, OpportunityStage.LEAD)

    def test_thread_and_message_deduplication(self) -> None:
        contact = self.store.upsert_contact(full_name="Samira Patel")
        thread = self.store.upsert_thread(
            thread_id="th-100",
            contact_id=contact.contact_id,
            subject="Staff Platform Role",
            unread_count=2,
            triage_category=TriageCategory.RECRUITER,
            priority=Priority.HIGH,
            has_scheduling_intent=True,
            injection_risk=False,
            last_message_at="2026-12-04T08:00:00Z",
            last_direction="inbound",
        )
        self.assertEqual(thread.thread_id, "th-100")

        inserted_1 = self.store.add_message(
            thread_id="th-100",
            sender_name="Samira Patel",
            direction="inbound",
            body="Are you free Tuesday for a quick intro call?",
            sent_at="2026-12-04T08:00:00Z",
            injection_flags=[],
        )
        inserted_2 = self.store.add_message(
            thread_id="th-100",
            sender_name="Samira Patel",
            direction="inbound",
            body="Are you free Tuesday for a quick intro call?",
            sent_at="2026-12-04T08:00:00Z",
            injection_flags=[],
        )
        self.assertTrue(inserted_1)
        self.assertFalse(inserted_2)
        self.assertEqual(len(self.store.list_messages("th-100")), 1)

    def test_short_ids_drafts_and_rolling_counts(self) -> None:
        contact = self.store.upsert_contact(full_name="Jordan Lee")
        d1 = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=contact.contact_id,
            thread_id=None,
            target_ref="th-1",
            payload={"text": "Thanks Jordan, happy to chat."},
            rationale="Recruiter outreach",
        )
        d2 = self.store.create_draft(
            action_type=ActionType.NEW_MESSAGE,
            contact_id=contact.contact_id,
            thread_id=None,
            target_ref="in/jordan",
            payload={"text": "Following up!"},
            rationale="Follow up",
        )
        self.assertEqual(d1.action_id, "D-001")
        self.assertEqual(d2.action_id, "D-002")
        self.assertEqual(d1.status, ActionStatus.PENDING_APPROVAL)

        self.store.update_draft_status(
            "D-001",
            ActionStatus.APPROVED,
            approved_at="2026-12-04T08:10:00Z",
            approval_note="looks good",
        )
        self.store.update_draft_status(
            "D-001",
            ActionStatus.EXECUTED,
            executed_at="2026-12-04T08:12:00Z",
            execution_step_ref="step 5",
        )
        count = self.store.count_executed_actions(
            [ActionType.REPLY, ActionType.NEW_MESSAGE],
            since_iso="2026-12-04T08:00:00Z",
        )
        self.assertEqual(count, 1)
        self.assertEqual(
            self.store.last_outbound_to_contact(contact.contact_id),
            "2026-12-04T08:12:00Z",
        )

    def test_followups_connections_posts_and_audit(self) -> None:
        contact = self.store.upsert_contact(full_name="Chris Morgan")
        fu = self.store.add_followup(
            contact_id=contact.contact_id,
            thread_id=None,
            due_at="2026-12-04T08:00:00Z",
            reason="Follow up on interview feedback",
        )
        self.assertEqual(fu.followup_id, "F-001")
        self.assertEqual(fu.status, FollowUpStatus.OPEN)
        due = self.store.list_due_followups(now_iso="2026-12-04T09:00:00Z")
        self.assertEqual(len(due), 1)

        conn = self.store.upsert_connection_request(
            request_id=None,
            direction="inbound",
            contact_id=contact.contact_id,
            note="Would love to connect about engineering roles.",
            triage_category=TriageCategory.RECRUITER,
            priority=Priority.HIGH,
            received_at="2026-12-04T07:30:00Z",
        )
        self.assertEqual(conn.request_id, "C-001")
        self.assertEqual(conn.status, ConnectionStatus.PENDING)

        post = self.store.create_post_draft(
            title="AI Agent Architecture",
            body="Deep modules beat shallow abstractions.",
            post_format=PostFormat.TEXT,
            slides=[],
            hashtags=["#softwareengineering"],
        )
        self.assertEqual(post.post_id, "P-001")
        self.assertEqual(post.status, PostStatus.DRAFT)

        self.store.record_audit("draft_created", "draft_action", "D-001", {"by": "test"})
        events = self.store.list_audit_events(limit=10)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event_type, "draft_created")

    def test_schedule_draft_retry_and_list_due_retries(self) -> None:
        contact = self.store.upsert_contact(full_name="Jamie Chen")
        draft = self.store.create_draft(
            action_type=ActionType.REPLY,
            contact_id=contact.contact_id,
            thread_id=None,
            target_ref="th-9",
            payload={"text": "Happy to chat."},
        )
        updated = self.store.schedule_draft_retry(
            draft.action_id,
            retry_count=1,
            next_retry_at="2026-12-19T21:15:00Z",
            retry_expires_at="2026-12-20T21:00:00Z",
            reason="browser dropped",
            now_iso="2026-12-19T21:00:00Z",
        )
        self.assertEqual(updated.status, ActionStatus.RETRY_PENDING)
        self.assertEqual(updated.retry_count, 1)
        self.assertEqual(updated.max_retries, 3)

        self.assertEqual(self.store.list_due_retries(now_iso="2026-12-19T21:10:00Z"), [])
        due = self.store.list_due_retries(now_iso="2026-12-19T21:15:00Z")
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0].action_id, draft.action_id)


if __name__ == "__main__":
    unittest.main()
