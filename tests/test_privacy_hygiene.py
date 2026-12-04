import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hardcoded_users_path", re.compile(r"/" + r"Users/")),
    ("hardcoded_home_path", re.compile(r"/" + r"home/")),
    ("personal_gmail", re.compile(r"@" + r"gmail\.com", re.IGNORECASE)),
    ("calendar_group_id", re.compile(r"@" + r"group\.calendar\.google\.com", re.IGNORECASE)),
    ("linkedin_cookie", re.compile(r"li_" + r"at=\S+")),
    ("github_pat", re.compile(r"(?:ghp|github_pat)" + r"_[A-Za-z0-9_]{10,}")),
    ("openai_key", re.compile(r"sk-" + r"proj-[A-Za-z0-9_-]{10,}")),
    ("google_api_key", re.compile(r"AIza" + r"Sy[A-Za-z0-9_-]{10,}")),
)

_SKIP_DIRS = {".git", "data", "__pycache__", ".venv", ".pytest_cache", "logs", "exports"}


class TestPrivacyHygiene(unittest.TestCase):
    def test_no_personal_paths_emails_or_secrets_in_repo(self) -> None:
        violations: list[str] = []
        for path in REPO_ROOT.rglob("*"):
            if not path.is_file():
                continue
            if any(part in _SKIP_DIRS for part in path.parts):
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(REPO_ROOT)
            for label, pattern in _FORBIDDEN_PATTERNS:
                if pattern.search(content):
                    violations.append(f"{rel}: matched {label}")

        self.assertEqual(violations, [], f"Privacy/secret violations found: {violations}")

    def test_gitignore_protects_runtime_data(self) -> None:
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for required in ("data/", "*.db", ".env", "logs/"):
            self.assertIn(required, gitignore)


if __name__ == "__main__":
    unittest.main()
