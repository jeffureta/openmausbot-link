import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from linkbot.cli import main


class TestCLI(unittest.TestCase):
    def _run(self, argv: list[str], *, stdin_text: str | None = None) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        if stdin_text is not None:
            with patch("sys.stdin", io.StringIO(stdin_text)), redirect_stdout(out), redirect_stderr(err):
                rc = main(argv)
        else:
            with redirect_stdout(out), redirect_stderr(err):
                rc = main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_status_and_env_data_dir_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"LINKBOT_DATA_DIR": tmp}):
                rc, out, _ = self._run(["status", "--json"])
                self.assertEqual(rc, 0)
                data = json.loads(out)
                self.assertEqual(data["unread_threads"], 0)
                self.assertTrue((Path(tmp) / "linkbot.db").exists())

    def test_thread_ingest_draft_authorize_gate_and_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            payload = {
                "thread_id": "th-cli-1",
                "contact_name": "Alex Rivera",
                "headline": "Senior Tech Recruiter",
                "subject": "Staff Engineer",
                "unread_count": 1,
                "messages": [
                    {
                        "sender_name": "Alex Rivera",
                        "direction": "inbound",
                        "body": "Are you free Thursday for an intro interview?",
                        "sent_at": "2026-12-04T08:00:00Z",
                    }
                ],
            }
            rc, out, _ = self._run(
                ["--db", db, "--json", "thread", "ingest", "--stdin"],
                stdin_text=json.dumps(payload),
            )
            self.assertEqual(rc, 0)
            ingested = json.loads(out)
            self.assertEqual(ingested["triage"]["category"], "recruiter")
            contact_id = ingested["contact"]["contact_id"]

            # Create draft
            rc_d, out_d, _ = self._run(
                [
                    "--db", db, "--json", "draft", "create",
                    "--type", "reply",
                    "--target", "th-cli-1",
                    "--contact-id", contact_id,
                    "--thread-id", "th-cli-1",
                    "--text", "Hi Alex, Thursday afternoon works well.",
                ]
            )
            self.assertEqual(rc_d, 0)
            draft_id = json.loads(out_d)["action_id"]
            self.assertEqual(draft_id, "D-001")

            # Authorize before approval -> exit code 2
            rc_unauth, _, err_unauth = self._run(
                ["--db", db, "--json", "draft", "authorize", draft_id]
            )
            self.assertEqual(rc_unauth, 2)
            self.assertIn("approved", err_unauth.lower())

            # Approve then authorize -> exit code 0
            rc_app, _, _ = self._run(["--db", db, "--json", "draft", "approve", draft_id])
            self.assertEqual(rc_app, 0)

            rc_auth, out_auth, _ = self._run(["--db", db, "--json", "draft", "authorize", draft_id])
            self.assertEqual(rc_auth, 0)
            self.assertEqual(json.loads(out_auth)["action_id"], draft_id)

            # Mark sent
            rc_sent, out_sent, _ = self._run(
                ["--db", db, "--json", "draft", "mark-sent", draft_id, "--step-ref", "step 7"]
            )
            self.assertEqual(rc_sent, 0)
            self.assertEqual(json.loads(out_sent)["status"], "executed")

            # Audit log
            rc_aud, out_aud, _ = self._run(["--db", db, "--json", "audit", "--limit", "5"])
            self.assertEqual(rc_aud, 0)
            self.assertGreaterEqual(len(json.loads(out_aud)), 3)

    def test_contacts_connections_followups_and_posts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            rc_c, out_c, _ = self._run(
                [
                    "--db", db, "--json", "contact", "upsert",
                    "--name", "Samira Patel",
                    "--url", "https://www.linkedin.com/in/samira-patel/",
                    "--headline", "VP Engineering",
                ]
            )
            self.assertEqual(rc_c, 0)
            cid = json.loads(out_c)["contact_id"]

            rc_nb1, out_nb1, _ = self._run(["--db", db, "--json", "contact", "needs-brief", cid])
            self.assertEqual(rc_nb1, 0)
            self.assertTrue(json.loads(out_nb1)["needs_briefing"])

            rc_br, _, _ = self._run(
                [
                    "--db", db, "--json", "contact", "brief", cid,
                    "--role", "VP Engineering",
                    "--company", "FinCo",
                    "--summary", "Leads platform org.",
                ]
            )
            self.assertEqual(rc_br, 0)

            rc_nb2, out_nb2, _ = self._run(["--db", db, "--json", "contact", "needs-brief", cid])
            self.assertEqual(rc_nb2, 0)
            self.assertFalse(json.loads(out_nb2)["needs_briefing"])

            # Connection note > 300 chars -> exit code 2
            rc_long_conn, _, _ = self._run(
                [
                    "--db", db, "--json", "connection", "queue-send",
                    "--contact-id", cid,
                    "--url", "https://www.linkedin.com/in/samira-patel/",
                    "--note", "x" * 301,
                ]
            )
            self.assertEqual(rc_long_conn, 2)

            # Followup add & complete
            rc_f, out_f, _ = self._run(
                [
                    "--db", db, "--json", "followup", "add",
                    "--contact-id", cid,
                    "--due", "2026-12-04T08:00:00Z",
                    "--reason", "Check in",
                ]
            )
            self.assertEqual(rc_f, 0)
            fid = json.loads(out_f)["followup_id"]

            rc_fd, out_fd, _ = self._run(
                ["--db", db, "--json", "followup", "due", "--now", "2026-12-04T09:00:00Z"]
            )
            self.assertEqual(rc_fd, 0)
            self.assertEqual(len(json.loads(out_fd)), 1)

            rc_fc, out_fc, _ = self._run(["--db", db, "--json", "followup", "complete", fid])
            self.assertEqual(rc_fc, 0)
            self.assertEqual(json.loads(out_fc)["status"], "done")

            # Post create, validate, preview-json, queue-publish
            rc_p, out_p, _ = self._run(
                [
                    "--db", db, "--json", "post", "create",
                    "--title", "Local AI",
                    "--body", "Local-first tools keep RAM low.",
                    "--hashtags", "#python,#ai",
                ]
            )
            self.assertEqual(rc_p, 0)
            pid = json.loads(out_p)["post_id"]

            rc_pv, out_pv, _ = self._run(["--db", db, "--json", "post", "preview-json", pid])
            self.assertEqual(rc_pv, 0)
            self.assertIn("linkedin", json.loads(out_pv)["posts"][0]["platforms"])

            rc_pq, out_pq, _ = self._run(["--db", db, "--json", "post", "queue-publish", pid])
            self.assertEqual(rc_pq, 0)
            self.assertEqual(json.loads(out_pq)["action_type"], "post_publish")

    def test_browser_preflight_and_draft_retry_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "test.db")
            rc_pf, out_pf, _ = self._run(["--db", db, "browser", "preflight", "--json"])
            self.assertIn(rc_pf, (0, 2))
            self.assertIn(json.loads(out_pf)["status"], ("ready", "degraded", "blocked"))

            rc_d, out_d, _ = self._run(
                [
                    "--db", db, "--json", "draft", "create",
                    "--type", "reply",
                    "--target", "th-cli-retry",
                    "--text", "Hi, thanks for reaching out.",
                ]
            )
            self.assertEqual(rc_d, 0)
            did = json.loads(out_d)["action_id"]
            self._run(["--db", db, "--json", "draft", "approve", did])

            rc_mr, out_mr, _ = self._run(
                ["--db", db, "--json", "draft", "mark-retry", did, "--reason", "browser dropped"]
            )
            self.assertEqual(rc_mr, 0)
            self.assertEqual(json.loads(out_mr)["status"], "retry_pending")

            rc_dr, out_dr, _ = self._run(
                ["--db", db, "--json", "draft", "due-retries", "--now", "2099-01-01T00:00:00Z"]
            )
            self.assertEqual(rc_dr, 0)
            self.assertIsInstance(json.loads(out_dr), list)


if __name__ == "__main__":
    unittest.main()
