"""Command-line interface for linkbot."""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from linkbot.guardrails import GuardrailError
from linkbot.models import (
    ActionStatus,
    ActionType,
    BrowserHealthStatus,
    ConnectionStatus,
    FollowUpStatus,
    OpportunityStage,
    PostFormat,
    PostStatus,
    RelationshipType,
    TriageCategory,
)
from linkbot.service import LinkService
from linkbot.store import LinkStore


def _resolve_db_path(explicit_db: str | None) -> Path:
    if explicit_db:
        return Path(explicit_db).expanduser()
    data_dir = os.environ.get("LINKBOT_DATA_DIR")
    if data_dir:
        return Path(data_dir).expanduser() / "linkbot.db"
    return Path.cwd() / "data" / "linkbot.db"


def _to_serializable(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    if isinstance(obj, list):
        return [_to_serializable(x) for x in obj]
    return obj


def _emit(data: Any, *, as_json: bool) -> None:
    payload = _to_serializable(data)
    if as_json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        if isinstance(payload, dict):
            for k, v in payload.items():
                print(f"{k}: {v}")
        elif isinstance(payload, list):
            for item in payload:
                print(json.dumps(item, default=str))
        else:
            print(payload)


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        raise ValueError("Expected JSON payload on stdin, got empty input.")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object on stdin.")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", dest="sub_db", default=None, help="Path to SQLite database file.")
    common.add_argument("--json", dest="sub_json", action="store_true", help="Emit machine-readable JSON.")

    parser = argparse.ArgumentParser(
        prog="linkbot",
        description="Zero-dependency LinkedIn productivity CLI with strict draft-first guardrails.",
    )
    parser.add_argument("--db", default=None, help="Path to SQLite database file.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")

    sub = parser.add_subparsers(dest="command", required=True)

    # status
    sub.add_parser("status", parents=[common], help="Show zero-browser inbox, draft, follow-up, and budget status.")

    # digest
    p_digest = sub.add_parser("digest", parents=[common], help="Generate morning or afternoon watch digest.")
    p_digest.add_argument("--mode", choices=["morning", "watch"], default="morning")
    p_digest.add_argument("--now", default=None)

    # thread
    p_thread = sub.add_parser("thread", help="Manage triaged LinkedIn message threads.")
    sub_thread = p_thread.add_subparsers(dest="subcommand", required=True)

    p_th_ingest = sub_thread.add_parser("ingest", parents=[common], help="Ingest a thread snapshot JSON.")
    p_th_ingest.add_argument("--stdin", action="store_true", required=True)

    p_th_list = sub_thread.add_parser("list", parents=[common], help="List threads.")
    p_th_list.add_argument("--unread", action="store_true")
    p_th_list.add_argument("--category", choices=[c.value for c in TriageCategory], default=None)
    p_th_list.add_argument("--include-archived", action="store_true")
    p_th_list.add_argument("--limit", type=int, default=50)

    p_th_show = sub_thread.add_parser("show", parents=[common], help="Show thread and messages.")
    p_th_show.add_argument("thread_id")

    p_th_arch = sub_thread.add_parser("archive", parents=[common], help="Archive a thread.")
    p_th_arch.add_argument("thread_id")

    # contact
    p_contact = sub.add_parser("contact", help="Career mini-CRM and profile briefing cache.")
    sub_contact = p_contact.add_subparsers(dest="subcommand", required=True)

    p_c_up = sub_contact.add_parser("upsert", parents=[common], help="Create or update a contact.")
    p_c_up.add_argument("--name", required=True)
    p_c_up.add_argument("--url", default=None)
    p_c_up.add_argument("--headline", default=None)
    p_c_up.add_argument("--company", default=None)
    p_c_up.add_argument("--role", default=None)
    p_c_up.add_argument("--relationship", choices=[r.value for r in RelationshipType], default=None)
    p_c_up.add_argument("--stage", choices=[s.value for s in OpportunityStage], default=None)
    p_c_up.add_argument("--tags", default=None, help="Comma-separated tags.")
    p_c_up.add_argument("--notes", default=None)

    p_c_show = sub_contact.add_parser("show", parents=[common], help="Show one contact.")
    p_c_show.add_argument("contact_id")

    p_c_list = sub_contact.add_parser("list", parents=[common], help="List contacts.")
    p_c_list.add_argument("--stage", choices=[s.value for s in OpportunityStage], default=None)
    p_c_list.add_argument("--limit", type=int, default=50)

    p_c_brief = sub_contact.add_parser("brief", parents=[common], help="Save profile briefing for a contact.")
    p_c_brief.add_argument("contact_id")
    p_c_brief.add_argument("--role", required=True)
    p_c_brief.add_argument("--company", required=True)
    p_c_brief.add_argument("--summary", required=True)
    p_c_brief.add_argument("--topics", default="")
    p_c_brief.add_argument("--mutual", default="")

    p_c_nb = sub_contact.add_parser("needs-brief", parents=[common], help="Check if profile briefing is stale.")
    p_c_nb.add_argument("contact_id")
    p_c_nb.add_argument("--ttl-days", type=int, default=7)

    # connection
    p_conn = sub.add_parser("connection", help="Manage connection requests.")
    sub_conn = p_conn.add_subparsers(dest="subcommand", required=True)

    p_cn_in = sub_conn.add_parser("ingest", parents=[common], help="Ingest an inbound connection request.")
    p_cn_in.add_argument("--name", required=True)
    p_cn_in.add_argument("--headline", default="")
    p_cn_in.add_argument("--note", default="")
    p_cn_in.add_argument("--url", default=None)

    p_cn_list = sub_conn.add_parser("list", parents=[common], help="List connection requests.")
    p_cn_list.add_argument("--status", choices=[s.value for s in ConnectionStatus], default=None)

    p_cn_acc = sub_conn.add_parser("queue-accept", parents=[common], help="Queue draft to accept connection.")
    p_cn_acc.add_argument("request_id")
    p_cn_acc.add_argument("--welcome-note", default="")

    p_cn_ign = sub_conn.add_parser("queue-ignore", parents=[common], help="Queue draft to ignore connection.")
    p_cn_ign.add_argument("request_id")

    p_cn_send = sub_conn.add_parser("queue-send", parents=[common], help="Queue outbound connection request.")
    p_cn_send.add_argument("--contact-id", required=True)
    p_cn_send.add_argument("--url", required=True)
    p_cn_send.add_argument("--note", default="")

    # draft
    p_draft = sub.add_parser("draft", help="Strict Draft-First outbound action queue.")
    sub_draft = p_draft.add_subparsers(dest="subcommand", required=True)

    p_dr_cr = sub_draft.add_parser("create", parents=[common], help="Create a pending_approval draft.")
    p_dr_cr.add_argument("--type", required=True, choices=[t.value for t in ActionType])
    p_dr_cr.add_argument("--target", required=True)
    p_dr_cr.add_argument("--contact-id", default=None)
    p_dr_cr.add_argument("--thread-id", default=None)
    p_dr_cr.add_argument("--text", default="")
    p_dr_cr.add_argument("--rationale", default="")

    p_dr_ed = sub_draft.add_parser("edit", parents=[common], help="Edit draft text (resets approval).")
    p_dr_ed.add_argument("action_id")
    p_dr_ed.add_argument("--text", required=True)

    p_dr_ls = sub_draft.add_parser("list", parents=[common], help="List drafts.")
    p_dr_ls.add_argument("--status", choices=[s.value for s in ActionStatus], default=None)

    p_dr_sh = sub_draft.add_parser("show", parents=[common], help="Show one draft.")
    p_dr_sh.add_argument("action_id")

    p_dr_ap = sub_draft.add_parser("approve", parents=[common], help="Approve a draft for execution.")
    p_dr_ap.add_argument("action_id")
    p_dr_ap.add_argument("--note", default="")

    p_dr_rj = sub_draft.add_parser("reject", parents=[common], help="Reject a draft.")
    p_dr_rj.add_argument("action_id")
    p_dr_rj.add_argument("--reason", default="")

    p_dr_au = sub_draft.add_parser("authorize", parents=[common], help="Verify approval, lint, and rate limits.")
    p_dr_au.add_argument("action_id")

    p_dr_ms = sub_draft.add_parser("mark-sent", parents=[common], help="Mark draft executed after browser send.")
    p_dr_ms.add_argument("action_id")
    p_dr_ms.add_argument("--step-ref", default="")

    p_dr_mf = sub_draft.add_parser("mark-failed", parents=[common], help="Mark draft failed.")
    p_dr_mf.add_argument("action_id")
    p_dr_mf.add_argument("--reason", required=True)

    p_dr_mr = sub_draft.add_parser("mark-retry", parents=[common], help="Schedule transient browser retry.")
    p_dr_mr.add_argument("action_id")
    p_dr_mr.add_argument("--reason", required=True)

    p_dr_dr = sub_draft.add_parser("due-retries", parents=[common], help="List retry_pending drafts ready now.")
    p_dr_dr.add_argument("--now", default=None)

    # followup
    p_fu = sub.add_parser("followup", help="Manage follow-up reminders.")
    sub_fu = p_fu.add_subparsers(dest="subcommand", required=True)

    p_fu_add = sub_fu.add_parser("add", parents=[common], help="Add follow-up reminder.")
    p_fu_add.add_argument("--contact-id", required=True)
    p_fu_add.add_argument("--thread-id", default=None)
    p_fu_add.add_argument("--due", required=True)
    p_fu_add.add_argument("--reason", required=True)

    p_fu_ls = sub_fu.add_parser("list", parents=[common], help="List follow-ups.")
    p_fu_ls.add_argument("--status", choices=[s.value for s in FollowUpStatus], default=None)

    p_fu_due = sub_fu.add_parser("due", parents=[common], help="List due follow-ups.")
    p_fu_due.add_argument("--now", default=None)

    p_fu_sn = sub_fu.add_parser("snooze", parents=[common], help="Snooze a follow-up.")
    p_fu_sn.add_argument("followup_id")
    p_fu_sn.add_argument("--due", required=True)

    p_fu_done = sub_fu.add_parser("complete", parents=[common], help="Complete a follow-up.")
    p_fu_done.add_argument("followup_id")

    # post
    p_post = sub.add_parser("post", help="Manage LinkedIn posts and carousels.")
    sub_post = p_post.add_subparsers(dest="subcommand", required=True)

    p_po_cr = sub_post.add_parser("create", parents=[common], help="Create a post draft.")
    p_po_cr.add_argument("--title", required=True)
    p_po_cr.add_argument("--body", default="")
    p_po_cr.add_argument("--stdin", action="store_true")
    p_po_cr.add_argument("--format", choices=[f.value for f in PostFormat], default="text")
    p_po_cr.add_argument("--hashtags", default="")

    p_po_ls = sub_post.add_parser("list", parents=[common], help="List post drafts.")
    p_po_ls.add_argument("--status", choices=[s.value for s in PostStatus], default=None)

    p_po_sh = sub_post.add_parser("show", parents=[common], help="Show a post draft.")
    p_po_sh.add_argument("post_id")

    p_po_val = sub_post.add_parser("validate", parents=[common], help="Validate post length, hook, and slides.")
    p_po_val.add_argument("post_id")

    p_po_pv = sub_post.add_parser("preview-json", parents=[common], help="Export social-posts preview JSON.")
    p_po_pv.add_argument("post_id")
    p_po_pv.add_argument("--account-name", default="LinkedIn Author")
    p_po_pv.add_argument("--account-handle", default="linkedin-author")
    p_po_pv.add_argument("--account-subtitle", default="Software Engineer")

    p_po_qp = sub_post.add_parser("queue-publish", parents=[common], help="Queue post for approval.")
    p_po_qp.add_argument("post_id")

    # audit
    p_audit = sub.add_parser("audit", parents=[common], help="List recent audit events.")
    p_audit.add_argument("--limit", type=int, default=30)

    # browser
    p_browser = sub.add_parser("browser", help="Read-only browser health diagnostics.")
    sub_browser = p_browser.add_subparsers(dest="subcommand", required=True)
    sub_browser.add_parser("preflight", parents=[common], help="Check RAM pressure, browser status, and stale processes.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    db_arg = args.db or getattr(args, "sub_db", None)
    as_json = bool(args.json or getattr(args, "sub_json", False))
    db_path = _resolve_db_path(db_arg)

    try:
        with LinkStore(db_path) as store:
            svc = LinkService(store)
            result = _dispatch(svc, store, args)
            _emit(result, as_json=as_json)
            if args.command == "browser" and args.subcommand == "preflight":
                if getattr(result, "status", None) == BrowserHealthStatus.BLOCKED:
                    return 2
            return 0
    except GuardrailError as exc:
        print(f"Guardrail refused: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"Not found: {exc}", file=sys.stderr)
        return 3
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"Invalid input: {exc}", file=sys.stderr)
        return 1


def _dispatch(svc: LinkService, store: LinkStore, args: argparse.Namespace) -> Any:
    if args.command == "status":
        return svc.status()

    if args.command == "digest":
        return svc.build_digest(mode=args.mode, now_iso=args.now)

    if args.command == "audit":
        return store.list_audit_events(limit=args.limit)

    if args.command == "browser":
        if args.subcommand == "preflight":
            return svc.browser_preflight()

    if args.command == "thread":
        if args.subcommand == "ingest":
            data = _read_stdin_json()
            return svc.ingest_thread_snapshot(
                thread_id=str(data["thread_id"]),
                contact_name=str(data["contact_name"]),
                messages=list(data.get("messages", [])),
                linkedin_url=data.get("linkedin_url"),
                headline=str(data.get("headline", "")),
                company=str(data.get("company", "")),
                subject=str(data.get("subject", "")),
                unread_count=int(data.get("unread_count", 0)),
            )
        if args.subcommand == "list":
            cat = TriageCategory(args.category) if args.category else None
            return store.list_threads(
                unread_only=args.unread,
                category=cat,
                include_archived=args.include_archived,
                limit=args.limit,
            )
        if args.subcommand == "show":
            th = store.get_thread(args.thread_id)
            if th is None:
                raise KeyError(args.thread_id)
            return {"thread": th, "messages": store.list_messages(args.thread_id)}
        if args.subcommand == "archive":
            return store.archive_thread(args.thread_id, archived=True)

    if args.command == "contact":
        if args.subcommand == "upsert":
            tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
            return store.upsert_contact(
                full_name=args.name,
                linkedin_url=args.url,
                headline=args.headline,
                company=args.company,
                role_title=args.role,
                relationship_type=RelationshipType(args.relationship) if args.relationship else None,
                opportunity_stage=OpportunityStage(args.stage) if args.stage else None,
                tags=tags,
                notes=args.notes,
            )
        if args.subcommand == "show":
            c = store.get_contact(args.contact_id)
            if c is None:
                raise KeyError(args.contact_id)
            return c
        if args.subcommand == "list":
            stage = OpportunityStage(args.stage) if args.stage else None
            return store.list_contacts(stage=stage, limit=args.limit)
        if args.subcommand == "brief":
            topics = [t.strip() for t in args.topics.split(",") if t.strip()]
            return svc.upsert_contact_briefing(
                args.contact_id,
                current_role=args.role,
                company=args.company,
                summary=args.summary,
                recent_topics=topics,
                mutual_context=args.mutual,
            )
        if args.subcommand == "needs-brief":
            return {
                "contact_id": args.contact_id,
                "needs_briefing": svc.needs_briefing(args.contact_id, ttl_days=args.ttl_days),
            }

    if args.command == "connection":
        if args.subcommand == "ingest":
            return svc.ingest_connection_request(
                sender_name=args.name,
                headline=args.headline,
                note=args.note,
                linkedin_url=args.url,
            )
        if args.subcommand == "list":
            st = ConnectionStatus(args.status) if args.status else None
            return store.list_connection_requests(status=st)
        if args.subcommand == "queue-accept":
            return svc.queue_connection_action(
                request_id=args.request_id,
                action_type=ActionType.CONNECTION_ACCEPT,
                welcome_note=args.welcome_note,
            )
        if args.subcommand == "queue-ignore":
            return svc.queue_connection_action(
                request_id=args.request_id,
                action_type=ActionType.CONNECTION_IGNORE,
            )
        if args.subcommand == "queue-send":
            return svc.queue_outbound_connection(
                contact_id=args.contact_id,
                linkedin_url=args.url,
                note=args.note,
            )

    if args.command == "draft":
        if args.subcommand == "create":
            return svc.create_draft(
                action_type=ActionType(args.type),
                target_ref=args.target,
                contact_id=args.contact_id,
                thread_id=args.thread_id,
                payload={"text": args.text},
                rationale=args.rationale,
            )
        if args.subcommand == "edit":
            return svc.edit_draft(args.action_id, payload={"text": args.text})
        if args.subcommand == "list":
            st = ActionStatus(args.status) if args.status else None
            return store.list_drafts(status=st)
        if args.subcommand == "show":
            d = store.get_draft(args.action_id)
            if d is None:
                raise KeyError(args.action_id)
            return d
        if args.subcommand == "approve":
            return svc.approve_draft(args.action_id, note=args.note)
        if args.subcommand == "reject":
            return svc.reject_draft(args.action_id, reason=args.reason)
        if args.subcommand == "authorize":
            return svc.authorize_draft(args.action_id)
        if args.subcommand == "mark-sent":
            return svc.mark_executed(args.action_id, step_ref=args.step_ref)
        if args.subcommand == "mark-failed":
            return svc.mark_failed(args.action_id, reason=args.reason)
        if args.subcommand == "mark-retry":
            return svc.mark_retry_pending(args.action_id, reason=args.reason)
        if args.subcommand == "due-retries":
            return svc.due_retries(now_iso=args.now)

    if args.command == "followup":
        if args.subcommand == "add":
            return svc.add_followup(
                contact_id=args.contact_id,
                thread_id=args.thread_id,
                due_at=args.due,
                reason=args.reason,
            )
        if args.subcommand == "list":
            st = FollowUpStatus(args.status) if args.status else None
            return store.list_followups(status=st)
        if args.subcommand == "due":
            return store.list_due_followups(now_iso=args.now)
        if args.subcommand == "snooze":
            return svc.snooze_followup(args.followup_id, due_at=args.due)
        if args.subcommand == "complete":
            return svc.complete_followup(args.followup_id)

    if args.command == "post":
        if args.subcommand == "create":
            if args.stdin:
                data = _read_stdin_json()
                return svc.create_post_draft(
                    title=str(data.get("title") or args.title),
                    body=str(data.get("body", "")),
                    post_format=PostFormat(data.get("post_format", args.format)),
                    slides=list(data.get("slides", [])),
                    hashtags=list(data.get("hashtags", [])),
                )
            tags = [t.strip() for t in args.hashtags.split(",") if t.strip()]
            return svc.create_post_draft(
                title=args.title,
                body=args.body,
                post_format=PostFormat(args.format),
                hashtags=tags,
            )
        if args.subcommand == "list":
            st = PostStatus(args.status) if args.status else None
            return store.list_post_drafts(status=st)
        if args.subcommand == "show":
            p = store.get_post_draft(args.post_id)
            if p is None:
                raise KeyError(args.post_id)
            return p
        if args.subcommand == "validate":
            return svc.validate_post_draft(args.post_id)
        if args.subcommand == "preview-json":
            return svc.export_post_preview(
                args.post_id,
                account_name=args.account_name,
                account_handle=args.account_handle,
                account_subtitle=args.account_subtitle,
            )
        if args.subcommand == "queue-publish":
            return svc.queue_post_publish(args.post_id)

    raise ValueError(f"Unsupported command: {args.command}")
