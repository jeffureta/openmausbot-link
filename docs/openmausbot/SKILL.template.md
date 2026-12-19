---
name: link-linkedin
description: "Operate LinkedIn inbox triage, strict draft-first replies, connection requests, profile briefings, follow-ups, post previews, and read-only Calendar scheduling checks using agent_browser and the local linkbot CLI."
---

# Link — LinkedIn Bot Runbook

Always run the local Python engine from `{{WORKSPACE_DIR}}`:

```bash
PYTHONPATH={{WORKSPACE_DIR}} LINKBOT_DATA_DIR={{WORKSPACE_DIR}}/data python3 -m linkbot --json <command>
```

## 1. Zero-Browser Status & Preflight Check
Always run preflight **before** opening `agent_browser`:
```bash
PYTHONPATH={{WORKSPACE_DIR}} LINKBOT_DATA_DIR={{WORKSPACE_DIR}}/data python3 -m linkbot status --json
PYTHONPATH={{WORKSPACE_DIR}} LINKBOT_DATA_DIR={{WORKSPACE_DIR}}/data python3 -m linkbot browser preflight --json
```
- If `status` is **`blocked`** (exit code `2`), do **not** launch Chrome. Report the reason/recommendation once and leave any approved actions in `retry_pending`.
- If `status` is **`degraded`**, proceed strictly **single-tab** and sequentially (no parallel browser actions).

## 2. Drain Approved Retries & Sync Inbox (via `agent_browser`)
0. Check for approved actions waiting for a healthy retry:
   ```bash
   PYTHONPATH={{WORKSPACE_DIR}} LINKBOT_DATA_DIR={{WORKSPACE_DIR}}/data python3 -m linkbot draft due-retries --json
   ```
   For each due retry `D-xxx`, run `linkbot draft authorize D-xxx --json`, execute in `agent_browser`, and mark sent (`mark-sent`). If a transient browser drop occurs, call `linkbot draft mark-retry D-xxx --reason "..." --json` (max 3 attempts within 24h; on exhaustion it becomes `failed` and you alert the user once).
1. Open `https://www.linkedin.com/messaging/` using `agent_browser_open`.
2. **Checkpoint Guard**: If the page shows a login form, 2FA prompt, CAPTCHA, or security verification, **stop immediately** and ask the user to sign in manually in Link's browser pane.
3. Read recent conversation headers and unread messages, then ingest each thread into `linkbot`:
   ```bash
   PYTHONPATH={{WORKSPACE_DIR}} LINKBOT_DATA_DIR={{WORKSPACE_DIR}}/data python3 -m linkbot thread ingest --stdin --json
   ```
4. If `triage.has_scheduling_intent` is `true`, check the user's Google Calendar (**read-only**) for availability in `{{OWNER_TIMEZONE}}` before drafting a reply.
5. Open `https://www.linkedin.com/mynetwork/invitation-manager/` and ingest pending invitations with `linkbot connection ingest`.

## 3. Profile & Sender Briefing Cache (7-Day TTL)
Before visiting a sender's LinkedIn profile, check:
```bash
PYTHONPATH={{WORKSPACE_DIR}} LINKBOT_DATA_DIR={{WORKSPACE_DIR}}/data python3 -m linkbot contact needs-brief <CONTACT_ID> --json
```
Only open the profile in `agent_browser` if `needs_briefing` is `true`, then cache the summary with `linkbot contact brief <CONTACT_ID> ...`.

## 4. Strict Draft-First Outbound Execution
1. Queue drafts with `linkbot draft create ... --json` (returns `D-xxx` in `pending_approval`).
2. Present the exact draft ID (`D-xxx`), recipient, and text to the user. Wait for explicit approval.
3. Once approved by the user:
   - Run `linkbot draft approve D-xxx --json`
   - Run `linkbot draft authorize D-xxx --json` — **if exit code is non-zero, STOP and report the guardrail refusal.**
   - Execute the action in `agent_browser` and record the step reference:
     `linkbot draft mark-sent D-xxx --step-ref "step N" --json`
   - If `agent_browser` drops or disconnects mid-action, schedule a bounded retry instead of failing immediately:
     `linkbot draft mark-retry D-xxx --reason "<error>" --json`

## 5. LinkedIn Posts & Carousels
1. Create and validate a post with `linkbot post create` and `linkbot post validate`.
2. Export preview JSON via `linkbot post preview-json P-xxx --json` and render it in chat using OpenMausBot's `social-posts` skill (`show_html`).
3. Queue for publish approval only when asked (`linkbot post queue-publish P-xxx --json`).
