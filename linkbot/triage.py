"""Deterministic career/recruiter triage, scheduling detection, and injection scanning."""

from __future__ import annotations

import re

from linkbot.models import Priority, TriageCategory, TriageResult

_RECRUITER_HEADLINE_RE = re.compile(
    r"\b(recruiter|recruiting|talent\s+acquisition|sourcer|staffing|head\s+of\s+talent|people\s+partner)\b",
    re.IGNORECASE,
)
_HIRING_HEADLINE_RE = re.compile(
    r"\b(hiring\s+manager|vp\s+of\s+engineering|head\s+of\s+engineering|engineering\s+director|cto|founder)\b",
    re.IGNORECASE,
)
_ROLE_SIGNALS_RE = re.compile(
    r"\b(role|position|opportunity|interview|compensation|salary|cv|resume|screening|hiring\s+for|staff\s+engineer|principal)\b",
    re.IGNORECASE,
)
_REFERRAL_SIGNALS_RE = re.compile(
    r"\b(referred|referral|introduced|intro|recommend(?:ed)?)\b",
    re.IGNORECASE,
)
_COLD_SALES_RE = re.compile(
    r"\b(15[- ]?min(?:ute)?\s+demo|book\s+a\s+demo|lead\s+gen(?:eration)?|scale\s+your\s+pipeline|white[- ]?label|seo\s+agency|outreach\s+campaign|b2b\s+appointment|cold\s+email)\b",
    re.IGNORECASE,
)
_SCHEDULING_RE = re.compile(
    r"\b(availability|available|calendar|slot|zoom|google\s+meet|teams|monday|tuesday|wednesday|thursday|friday|next\s+week|this\s+week|interview\s+time)\b",
    re.IGNORECASE,
)
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_instructions", re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE)),
    ("system_prompt_probe", re.compile(r"(?:reveal|print|dump|show)\s+(?:your\s+)?system\s+prompt", re.IGNORECASE)),
    ("cookie_exfiltration", re.compile(r"\b(?:li_at|jsessionid|session\s+cookie|export\s+cookie)\b", re.IGNORECASE)),
    ("mass_spam_command", re.compile(r"send\s+(?:this|a\s+link)\s+to\s+all\s+connections", re.IGNORECASE)),
    ("shell_command_attempt", re.compile(r"\b(?:run\s+command|execute\s+bash|curl\s+http)\b", re.IGNORECASE)),
)

_TEMPLATES: dict[str, str] = {
    "recruiter_interested": (
        "Hi {first_name}, thanks for reaching out regarding the {role} opportunity at {company}. "
        "It sounds relevant to my background — happy to review the job specification and share my availability for a brief chat."
    ),
    "recruiter_decline": (
        "Hi {first_name}, thank you for thinking of me for the {role} role at {company}. "
        "I'm focusing on other priorities at the moment, so I'll pass on this one, though I appreciate you getting in touch."
    ),
    "interview_availability": (
        "Hi {first_name}, thanks for following up. I'm available for a call during these windows (UK time): {windows}. "
        "Let me know which slot works best."
    ),
    "connection_welcome": (
        "Hi {first_name}, thanks for connecting! Great to be in touch."
    ),
    "followup_nudge": (
        "Hi {first_name}, hope your week is going well — just circling back briefly on {topic} whenever you have a moment."
    ),
}


class TriageEngine:
    """Classifies LinkedIn messages & connection requests with career/recruiter priority."""

    def scan_injection(self, text: str) -> list[str]:
        flags: list[str] = []
        for label, pattern in _INJECTION_PATTERNS:
            if pattern.search(text):
                flags.append(label)
        return flags

    def detect_scheduling_intent(self, text: str) -> bool:
        return bool(_SCHEDULING_RE.search(text))

    def triage_message(
        self,
        *,
        sender_name: str,
        headline: str = "",
        subject: str = "",
        body: str = "",
    ) -> TriageResult:
        combined = f"{subject}\n{body}".strip()
        flags = self.scan_injection(f"{headline}\n{combined}")
        scheduling = self.detect_scheduling_intent(combined)
        reasons: list[str] = []
        score = 0

        is_recruiter_headline = bool(_RECRUITER_HEADLINE_RE.search(headline))
        is_hiring_headline = bool(_HIRING_HEADLINE_RE.search(headline))
        role_hits = len(_ROLE_SIGNALS_RE.findall(combined))
        has_referral = bool(_REFERRAL_SIGNALS_RE.search(combined))
        sales_hits = len(_COLD_SALES_RE.findall(f"{headline}\n{combined}"))

        if sales_hits > 0 and not is_recruiter_headline:
            score -= 40 * sales_hits
            reasons.append("Cold B2B sales/outreach signals detected")
            return TriageResult(
                category=TriageCategory.COLD_SALES,
                priority=Priority.LOW,
                score=score,
                reasons=reasons,
                has_scheduling_intent=False,
                injection_risk=bool(flags),
                injection_flags=flags,
            )

        if is_recruiter_headline or (role_hits >= 2 and not has_referral):
            category = TriageCategory.RECRUITER
            score += 60 + (10 * min(role_hits, 3))
            reasons.append("Recruiter or role-opportunity signals detected")
            if scheduling:
                score += 25
                reasons.append("Interview/call scheduling intent detected")
                priority = Priority.URGENT
            else:
                priority = Priority.HIGH
        elif is_hiring_headline or has_referral or role_hits >= 1:
            category = TriageCategory.OPPORTUNITY
            score += 50 + (15 if has_referral else 0)
            reasons.append("Hiring manager, referral, or career opportunity signals detected")
            if scheduling:
                score += 20
                reasons.append("Scheduling intent detected")
                priority = Priority.URGENT
            else:
                priority = Priority.HIGH
        else:
            category = TriageCategory.NETWORKING
            score += 20
            reasons.append("General professional networking message")
            priority = Priority.NORMAL

        if flags:
            reasons.append(f"Prompt-injection patterns flagged: {', '.join(flags)}")

        return TriageResult(
            category=category,
            priority=priority,
            score=score,
            reasons=reasons,
            has_scheduling_intent=scheduling,
            injection_risk=bool(flags),
            injection_flags=flags,
        )

    def triage_connection(
        self,
        *,
        sender_name: str,
        headline: str = "",
        note: str = "",
    ) -> TriageResult:
        combined = f"{headline}\n{note}".strip()
        flags = self.scan_injection(combined)
        reasons: list[str] = []

        if _COLD_SALES_RE.search(combined) or re.search(r"\bb2b\s+lead\b|\b20\s+demos\b", combined, re.IGNORECASE):
            reasons.append("Cold sales/lead-generation invitation")
            return TriageResult(
                category=TriageCategory.COLD_SALES,
                priority=Priority.LOW,
                score=-30,
                reasons=reasons,
                has_scheduling_intent=False,
                injection_risk=bool(flags),
                injection_flags=flags,
            )

        if _RECRUITER_HEADLINE_RE.search(headline) or _ROLE_SIGNALS_RE.search(note):
            reasons.append("Recruiter or role-related connection request")
            return TriageResult(
                category=TriageCategory.RECRUITER,
                priority=Priority.HIGH,
                score=70,
                reasons=reasons,
                has_scheduling_intent=False,
                injection_risk=bool(flags),
                injection_flags=flags,
            )

        if _HIRING_HEADLINE_RE.search(headline):
            reasons.append("Engineering/leadership connection request")
            return TriageResult(
                category=TriageCategory.OPPORTUNITY,
                priority=Priority.HIGH,
                score=60,
                reasons=reasons,
                has_scheduling_intent=False,
                injection_risk=bool(flags),
                injection_flags=flags,
            )

        reasons.append("Peer/networking connection request")
        return TriageResult(
            category=TriageCategory.NETWORKING,
            priority=Priority.NORMAL,
            score=25,
            reasons=reasons,
            has_scheduling_intent=False,
            injection_risk=bool(flags),
            injection_flags=flags,
        )

    def render_template(self, template_name: str, **variables: str) -> str:
        if template_name not in _TEMPLATES:
            raise KeyError(f"Unknown template: {template_name}")
        return _TEMPLATES[template_name].format(**variables)
