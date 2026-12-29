#!/usr/bin/env python3
"""Tests for fetch_pr_feedback.py: severity labels, bots, and deleted accounts.

Run: python3 test_fetch_pr_feedback.py
"""

import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_pr_feedback as feedback  # noqa: E402


class SeverityTests(unittest.TestCase):
    def test_bold_severity_labels(self):
        for body, level in (
            ("**High Severity**", "high"),
            ("**Medium Severity**", "medium"),
            ("**Low Severity**", "low"),
            ("**Critical Severity**", "high"),
            ("**mEdIuM sEvErItY**", "medium"),
            ("### Wrong condition\n\n**Medium Severity**\n\nThe details.", "medium"),
            ("This has **Medium Severity** in a sentence.", None),
            ("Medium Severity", None),
        ):
            with self.subTest(body=body):
                self.assertEqual(feedback.detect_logaf(body), level)

    def test_a_prefix_wins_over_a_bold_label(self):
        self.assertEqual(feedback.detect_logaf("h: fix this\n\n**Low Severity**"), "high")
        self.assertEqual(feedback.detect_logaf("m: fix this\n\n**Low Severity**"), "medium")
        self.assertEqual(feedback.detect_logaf("l: a detail\n\n**High Severity**"), "low")

    def test_review_bots_are_read_and_info_bots_are_not(self):
        body = "Title\n\n**Medium Severity**"
        self.assertTrue(feedback.is_review_bot("capy-ai[bot]"))
        for login, level in (("capy-ai[bot]", "medium"), ("codecov[bot]", "bot")):
            with self.subTest(login=login):
                self.assertEqual(feedback.categorize_comment({"user": {"login": login}}, body), level)

    def test_a_comment_without_an_account(self):
        for comment in ({"author": None}, {"user": None}, {"author": None, "user": None}, {}):
            with self.subTest(comment=comment):
                self.assertEqual(feedback.categorize_comment(comment, "h: fix this"), "high")


class ReportTests(unittest.TestCase):
    """main() with GitHub's answers replaced."""

    def report(self, pr_author):
        thread = {"id": "T1", "isResolved": False, "isOutdated": False, "path": "a.py", "line": 1,
                  "comments": {"nodes": [{"author": None, "body": "h: from a thread"}]}}
        pull = {"number": 1, "url": "u", "title": "t", "author": pr_author,
                "reviews": [{"state": "CHANGES_REQUESTED", "author": None, "body": "from a review"}]}
        out = io.StringIO()
        with mock.patch.object(feedback, "get_repo_info", return_value=("owner", "repo")), \
                mock.patch.object(feedback, "get_pr_info", return_value=pull), \
                mock.patch.object(feedback, "get_review_threads", return_value=[thread]), \
                mock.patch.object(feedback, "get_issue_comments",
                                  return_value=[{"user": None, "body": "h: from a comment", "html_url": "u"}]), \
                mock.patch.object(sys, "argv", ["fetch_pr_feedback.py"]), contextlib.redirect_stdout(out):
            feedback.main()
        return json.loads(out.getvalue())

    def test_feedback_from_deleted_accounts_is_reported(self):
        # The second case: the PR's author is deleted too, which must not look like a self-comment.
        for pr_author in ({"login": "someone"}, None):
            with self.subTest(pr_author=pr_author):
                text = json.dumps(self.report(pr_author)["feedback"]["high"])
                for source in ("thread", "review", "comment"):
                    self.assertIn(f"from a {source}", text)


if __name__ == "__main__":
    unittest.main()
