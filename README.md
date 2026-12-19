# openmausbot-link (`linkbot`)

Zero-dependency **Python 3.15 + SQLite** LinkedIn productivity engine and **OpenMausBot** skill with **Strict Draft-First** guardrails, career/recruiter inbox triage, follow-up tracking, 7-day profile briefing cache, connection triage, and visual post/carousel previews.

## Architecture

- **Transport**: OpenMausBot's built-in `agent_browser` (isolated persistent browser profile) handles live LinkedIn web interactions and manual login/2FA handoffs.
- **Deterministic Core (`linkbot/`)**: Zero-dependency Python package + SQLite (`WAL` mode) that runs on demand with zero background daemon overhead:
  - `models.py` — Canonical domain models and enums (`docs/ubiquitous-language.md`).
  - `store.py` — SQLite repository with short human-friendly IDs (`D-001`, `F-001`, `C-001`, `P-001`) and append-only `audit_log`.
  - `triage.py` — Career & recruiter priority scoring, cold-sales filtering, scheduling intent detection, and prompt-injection flagging.
  - `browser_health.py` — Read-only macOS memory-pressure, `openmausbot browser status`, and stale-process preflight checker (`ready` | `degraded` | `blocked`).
  - `guardrails.py` — Strict Draft-First approval gate, bounded deferred auto-retry (`retry_pending`, max 3 attempts / 24h), rolling hourly/daily rate limits (`15 msgs/day`, `5 msgs/hr`, `10 connections/day`, `2 posts/day`, `12h` recipient cooldown), and outbound text linting.
  - `content.py` — Post/carousel validator and `social-posts` visual preview JSON exporter.
  - `service.py` — Application façade coordinating all 6 workflows and quiet/morning digests.
  - `cli.py` — Machine-readable `--json` CLI (`python3 -m linkbot`).

## Quick Start

```bash
# Run the full test suite (in-memory SQLite, < 0.2s)
python3 -m unittest discover -s tests -v

# Check status against a local database
LINKBOT_DATA_DIR=./data python3 -m linkbot status --json
```

## OpenMausBot Integration

Sanitized templates for configuring your own OpenMausBot agent, private skill, and daily routines live in `docs/openmausbot/`:
- `docs/openmausbot/SOUL.template.md`
- `docs/openmausbot/SKILL.template.md`
- `docs/openmausbot/routines.template.json`

## License

MIT — see [LICENSE](LICENSE).
