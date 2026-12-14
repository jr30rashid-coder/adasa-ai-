from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "publishing" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import publish_comparison_draft as publisher  # noqa: E402


class PublishComparisonDraftTests(unittest.TestCase):
    def test_all_five_reviewed_drafts_validate_and_select_individually(self) -> None:
        posts = publisher._load_draft_bundle(publisher.DEFAULT_BUNDLE)
        self.assertEqual(len(posts), 5)
        self.assertEqual({post["post_id"] for post in posts}, set(publisher.EXPECTED_POSTS))
        for post_id in publisher.EXPECTED_POSTS:
            self.assertEqual(publisher.select_draft(posts, post_id)["post_id"], post_id)

    def test_default_run_is_no_network_dry_run(self) -> None:
        post_id = next(iter(publisher.EXPECTED_POSTS))
        output = io.StringIO()
        with patch.object(publisher, "send_telegram", side_effect=AssertionError("dry-run attempted a send")):
            with contextlib.redirect_stdout(output):
                result = publisher.main(["--post-id", post_id])
        self.assertEqual(result, 0)
        self.assertIn("no Telegram request was made", output.getvalue())

    def test_unknown_post_id_is_rejected(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stderr(output):
            result = publisher.main(["--post-id", "telegram-tool-12-autogpt"])
        self.assertEqual(result, 2)
        self.assertIn("not one of the five", output.getvalue())

    def test_bundle_rejects_r8_data_in_publish_text(self) -> None:
        document = json.loads(publisher.DEFAULT_BUNDLE.read_text(encoding="utf-8"))
        document["posts"][0]["text"] += " R8"
        with tempfile.TemporaryDirectory() as temp_dir:
            bundle = Path(temp_dir) / "comparison-drafts.json"
            bundle.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(publisher.PublishError, "R8"):
                publisher._load_draft_bundle(bundle)

    def test_bundle_rejects_a_third_tool_in_comparison_text(self) -> None:
        document = json.loads(publisher.DEFAULT_BUNDLE.read_text(encoding="utf-8"))
        document["posts"][0]["text"] += " Runway"
        with tempfile.TemporaryDirectory() as temp_dir:
            bundle = Path(temp_dir) / "comparison-drafts.json"
            bundle.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(publisher.PublishError, "outside its two-tool comparison"):
                publisher._load_draft_bundle(bundle)


if __name__ == "__main__":
    unittest.main()
