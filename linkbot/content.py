"""LinkedIn post & carousel validation and OpenMausBot social-posts preview export."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from linkbot.models import PostDraft, PostFormat

MAX_LINKEDIN_POST_CHARS = 3000
LINKEDIN_HOOK_CUTOFF_CHARS = 150
RECOMMENDED_CAROUSEL_MIN_SLIDES = 5
RECOMMENDED_CAROUSEL_MAX_SLIDES = 10
RECOMMENDED_SLIDE_MAX_WORDS = 40


@dataclass(frozen=True)
class ContentValidationResult:
    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    char_count: int = 0


class ContentEngine:
    """Validates LinkedIn posts/carousels and builds social-posts preview payloads."""

    def render_full_text(self, post: PostDraft) -> str:
        body = post.body.strip()
        if post.hashtags:
            tags = " ".join(
                tag if tag.startswith("#") else f"#{tag}" for tag in post.hashtags if tag.strip()
            )
            if tags:
                return f"{body}\n\n{tags}".strip()
        return body

    def validate_post(self, post: PostDraft) -> ContentValidationResult:
        errors: list[str] = []
        warnings: list[str] = []
        full_text = self.render_full_text(post)
        char_count = len(full_text)

        if not full_text:
            errors.append("Post body cannot be empty.")
        if char_count > MAX_LINKEDIN_POST_CHARS:
            errors.append(
                f"Post length ({char_count}) exceeds LinkedIn maximum ({MAX_LINKEDIN_POST_CHARS} characters)."
            )

        first_line = full_text.splitlines()[0] if full_text else ""
        if len(first_line) > LINKEDIN_HOOK_CUTOFF_CHARS:
            warnings.append(
                f"Opening hook is {len(first_line)} chars (> {LINKEDIN_HOOK_CUTOFF_CHARS}); LinkedIn may truncate before '...see more'."
            )

        if post.post_format == PostFormat.CAROUSEL:
            slide_count = len(post.slides)
            if slide_count == 0:
                errors.append("Carousel post must contain at least one slide.")
            else:
                if slide_count < RECOMMENDED_CAROUSEL_MIN_SLIDES:
                    warnings.append(
                        f"Carousel has {slide_count} slide(s); {RECOMMENDED_CAROUSEL_MIN_SLIDES}-{RECOMMENDED_CAROUSEL_MAX_SLIDES} slides is recommended."
                    )
                elif slide_count > RECOMMENDED_CAROUSEL_MAX_SLIDES:
                    warnings.append(
                        f"Carousel has {slide_count} slides; keeping carousels <= {RECOMMENDED_CAROUSEL_MAX_SLIDES} slides is recommended."
                    )
                for idx, slide in enumerate(post.slides, start=1):
                    words = self._count_slide_words(slide)
                    if words > RECOMMENDED_SLIDE_MAX_WORDS:
                        warnings.append(
                            f"Slide {idx} has {words} words (> {RECOMMENDED_SLIDE_MAX_WORDS}); keep slides concise."
                        )

        return ContentValidationResult(
            valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            char_count=char_count,
        )

    @staticmethod
    def _count_slide_words(slide: dict[str, Any]) -> int:
        words = 0
        for val in slide.values():
            if isinstance(val, str):
                words += len(val.split())
            elif isinstance(val, list):
                words += sum(len(str(item).split()) for item in val)
        return words

    def export_social_posts_preview(
        self,
        post: PostDraft,
        *,
        account_name: str = "LinkedIn Author",
        account_handle: str = "linkedin-author",
        account_subtitle: str = "Software Engineer",
    ) -> dict[str, Any]:
        """Return JSON matching OpenMausBot's bundled social-posts skill schema."""
        full_text = self.render_full_text(post)
        media: list[dict[str, Any]] = []
        if post.post_format == PostFormat.CAROUSEL and post.slides:
            media = [dict(slide) for slide in post.slides]

        return {
            "account": {
                "name": account_name,
                "handle": account_handle,
                "subtitle": account_subtitle,
            },
            "posts": [
                {
                    "title": post.title,
                    "when": "Draft",
                    "text": full_text,
                    "media": media,
                    "platforms": {
                        "linkedin": {},
                    },
                }
            ],
        }
