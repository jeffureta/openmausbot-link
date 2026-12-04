# Ubiquitous Language — `linkbot`

Canonical domain vocabulary shared across `linkbot/` modules, SQLite schema, CLI commands, unit tests, and OpenMausBot prompts.

- **Contact**: A LinkedIn person tracked in the career mini-CRM, identified by `contact_id` (and optionally `linkedin_url`), with `relationship_type`, `opportunity_stage`, `tags`, `notes`, and cached `ProfileBriefing`.
- **Thread**: A LinkedIn messaging conversation (`thread_id`) linked to a `Contact`, holding unread counts, `TriageCategory`, `Priority`, `has_scheduling_intent`, and `injection_risk`.
- **Message**: An individual inbound or outbound message (`message_id`) within a `Thread`, with `injection_flags` recorded without mutating the original body.
- **TriageResult**: The deterministic classification output (`category`, `priority`, `score`, `reasons`, `has_scheduling_intent`, `injection_risk`, `injection_flags`) for a thread or connection request.
- **DraftAction**: An outbound action (`reply`, `new_message`, `connection_accept`, `connection_ignore`, `connection_request`, `post_publish`) identified by a short ID (e.g. `D-001`) that must remain in `pending_approval` until explicitly approved by the user.
- **AuthorizationReceipt**: The short-lived verification object returned by `GuardrailEngine.authorize()` confirming `approved` status, clean outbound text lint, rolling rate-limit headroom, and recipient cooldown compliance.
- **FollowUp**: A scheduled reminder (`F-001`) tied to a `Contact` (and optionally a `Thread`) with `due_at`, `reason`, and `status` (`open`, `snoozed`, `done`, `cancelled`).
- **ConnectionRequest**: An inbound or outbound LinkedIn invitation (`C-001`) with triage metadata and status.
- **ProfileBriefing**: Cached summary of a `Contact`'s current role, company, and recent activity, refreshed when older than the TTL (default 7 days).
- **PostDraft**: A LinkedIn text post or document carousel (`P-001`) validated against character and slide bounds and exportable to OpenMausBot's `social-posts` preview JSON format.
- **AuditEvent**: An append-only record in `audit_log` capturing every ingestion, triage, approval, rejection, authorization, execution, and failure event.
- **RateLimitConfig**: Rolling hourly/daily outbound caps and per-recipient cooldown configuration.
