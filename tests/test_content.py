import unittest

from linkbot.content import ContentEngine
from linkbot.models import PostDraft, PostFormat, PostStatus


class TestContentEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = ContentEngine()

    def test_validate_text_post_enforces_3000_char_limit_and_hook_warning(self) -> None:
        ok_post = PostDraft(
            post_id="P-001",
            title="Short Hook",
            body="Why local-first tools win.\n\nThey run fast and stay private.",
            post_format=PostFormat.TEXT,
            slides=[],
            hashtags=["#python"],
            status=PostStatus.DRAFT,
            created_at="2026-12-04T08:00:00Z",
            updated_at="2026-12-04T08:00:00Z",
        )
        res_ok = self.engine.validate_post(ok_post)
        self.assertTrue(res_ok.valid)
        self.assertEqual(res_ok.warnings, [])

        long_hook = PostDraft(
            post_id="P-002",
            title="Long Hook",
            body=("A" * 165) + "\n\nBody text.",
            post_format=PostFormat.TEXT,
            slides=[],
            hashtags=[],
            status=PostStatus.DRAFT,
            created_at="2026-12-04T08:00:00Z",
            updated_at="2026-12-04T08:00:00Z",
        )
        res_warn = self.engine.validate_post(long_hook)
        self.assertTrue(res_warn.valid)
        self.assertTrue(any("150" in w for w in res_warn.warnings))

        too_long = PostDraft(
            post_id="P-003",
            title="Too Long",
            body="x" * 3001,
            post_format=PostFormat.TEXT,
            slides=[],
            hashtags=[],
            status=PostStatus.DRAFT,
            created_at="2026-12-04T08:00:00Z",
            updated_at="2026-12-04T08:00:00Z",
        )
        res_err = self.engine.validate_post(too_long)
        self.assertFalse(res_err.valid)
        self.assertTrue(any("3000" in e for e in res_err.errors))

    def test_validate_carousel_post_checks_slides_and_exports_social_posts_json(self) -> None:
        carousel = PostDraft(
            post_id="P-004",
            title="5 Rules for Deep Modules",
            body="Here is how we keep agent codebases maintainable.",
            post_format=PostFormat.CAROUSEL,
            slides=[
                {"layout": "cover", "kicker": "Architecture", "title": "5 Rules for Deep Modules"},
                {"layout": "points", "title": "Rule 1", "points": ["Hide complexity behind simple APIs"]},
                {"layout": "points", "title": "Rule 2", "points": ["Keep tests in memory"]},
                {"layout": "points", "title": "Rule 3", "points": ["Avoid shallow wrappers"]},
                {"layout": "quote", "quote": "Invest in design every day.", "by": "Kent Beck"},
            ],
            hashtags=["#architecture", "#tdd"],
            status=PostStatus.DRAFT,
            created_at="2026-12-04T08:00:00Z",
            updated_at="2026-12-04T08:00:00Z",
        )
        res = self.engine.validate_post(carousel)
        self.assertTrue(res.valid)

        preview = self.engine.export_social_posts_preview(
            carousel,
            account_name="Sample Engineer",
            account_handle="sample-engineer",
            account_subtitle="Software Engineer",
        )
        self.assertEqual(preview["account"]["name"], "Sample Engineer")
        self.assertEqual(len(preview["posts"]), 1)
        post_entry = preview["posts"][0]
        self.assertEqual(post_entry["title"], "5 Rules for Deep Modules")
        self.assertEqual(len(post_entry["media"]), 5)
        self.assertIn("linkedin", post_entry["platforms"])
        self.assertIn("#architecture", post_entry["text"])


if __name__ == "__main__":
    unittest.main()
