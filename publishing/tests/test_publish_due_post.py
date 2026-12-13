from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from publish_due_post import main, select_due_post, send_telegram  # noqa: E402
from validate_publish_queue import DEFAULT_QUEUE, validate_queue  # noqa: E402


BASE_QUEUE = {
    "schema_version": 1,
    "campaign": "Test queue",
    "platform": "telegram",
    "timezone": "UTC",
    "source_snapshot": {
        "file_name": "test.csv",
        "sha256": "a" * 64,
        "audit_date": "2026-12-12",
    },
    "posts": [],
}


def approved_post(post_id: str = "telegram-tool-12", publish_at: str = "2026-12-12T10:00:00Z") -> dict[str, object]:
    return {
        "post_id": post_id,
        "tool_id": 12,
        "tool_name": "AutoGPT",
        "status": "approved",
        "approved_for_publication": True,
        "verified_at": "2026-12-12",
        "publish_at": publish_at,
        "approval": {
            "approved_by": "owner",
            "approved_at": "2026-12-12T09:00:00Z",
            "approval_ref": "manual-review-2026-12-12",
        },
        "research_ref": "publishing/research/auto-gpt-tool-12-2026-12-12.md",
        "official_url": "https://agpt.co/",
        "source_urls": [
            "https://agpt.co/pricing/",
            "https://agpt.co/docs/platform",
        ],
        "text": "مسودة تعليمية عن AutoGPT. الرابط الرسمي: https://agpt.co/",
    }


class PublishQueueValidationTests(unittest.TestCase):
    def test_approved_r8_queue_uses_revised_educational_posts(self) -> None:
        document = json.loads(DEFAULT_QUEUE.read_text(encoding="utf-8"))
        posts = document["posts"]
        expected_tool_ids = [12, 14, 55, 62, 144, 155, 186, 317, 323, 328]
        self.assertEqual([post["tool_id"] for post in posts], expected_tool_ids)
        self.assertEqual(
            [post["publish_at"] for post in posts],
            [
                "2026-12-13T20:00:00Z",
                "2026-12-13T20:30:00Z",
                "2026-12-13T21:00:00Z",
                "2026-12-13T21:30:00Z",
                "2026-12-13T22:00:00Z",
                "2026-12-13T22:30:00Z",
                "2026-12-13T23:00:00Z",
                "2026-12-13T23:30:00Z",
                "2026-12-14T00:00:00Z",
                "2026-12-14T00:30:00Z",
            ],
        )
        self.assertEqual(document["schedule_revision"]["authorized_by"], "User via Arena")
        self.assertIn("every 30 minutes", document["schedule_revision"]["reference"])
        self.assertEqual(document["content_revision"]["authorized_by"], "User via Arena")
        self.assertIn("replace the ten existing queue texts", document["content_revision"]["reference"])
        self.assertIn("removed", document["content_revision"]["reference"])
        self.assertTrue(
            all(post["status"] == "approved" and post["approved_for_publication"] is True for post in posts)
        )
        self.assertTrue(
            all(
                post["approval"]["approved_by"] == "User via Arena"
                and "replace the existing queue text" in post["approval"]["approval_ref"]
                for post in posts
            )
        )

        root = DEFAULT_QUEUE.parents[2]
        draft_dir = DEFAULT_QUEUE.parents[1] / "drafts"
        self.assertEqual(list(draft_dir.glob("telegram_tool_*_2026-12-12.json")), [])
        self.assertTrue((draft_dir / "telegram_tools_2026-12-12.json").is_file())
        for post in posts:
            with self.subTest(tool_id=post["tool_id"]):
                self.assertNotIn("draft_ref", post)
                research = root / post["research_ref"]
                comparison = root / post["comparison_ref"]
                self.assertTrue(research.is_file())
                self.assertTrue(comparison.is_file())
                table_rows = [
                    line for line in comparison.read_text(encoding="utf-8").splitlines() if line.startswith("| **")
                ]
                self.assertEqual(len(table_rows), 5)
        self.assertEqual(validate_queue(document), [])

    def test_approved_fresh_official_post_is_valid(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        document["posts"] = [approved_post()]
        self.assertEqual(validate_queue(document), [])

    def test_draft_cannot_enter_publish_queue(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post()
        post["status"] = "draft"
        post["approved_for_publication"] = False
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("status must be 'approved'" in error for error in errors))
        self.assertTrue(any("approved_for_publication must be true" in error for error in errors))

    def test_external_link_in_post_is_rejected(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post()
        post["text"] += " https://example.org/"
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("non-official link" in error for error in errors))

    def test_non_official_source_domain_is_rejected(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post()
        post["source_urls"] = ["https://not-agpt.co/pricing/"]
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("official site domain" in error for error in errors))

    def test_verification_older_than_30_days_is_rejected(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post(publish_at="2027-02-01T10:00:00Z")
        post["approval"]["approved_at"] = "2027-01-31T09:00:00Z"
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("more than 30 days" in error for error in errors))

    def test_only_one_post_may_use_a_utc_half_hour_slot(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        first = approved_post("telegram-tool-12")
        second = approved_post("telegram-tool-14")
        second["tool_id"] = 14
        second["tool_name"] = "Chatbase"
        document["posts"] = [first, second]
        errors = validate_queue(document)
        self.assertTrue(any("duplicates an existing UTC half-hour slot" in error for error in errors))

    def test_publish_time_must_be_on_a_utc_half_hour_boundary(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post(publish_at="2026-12-12T10:15:00Z")
        post["approval"]["approved_at"] = "2026-12-12T09:00:00Z"
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("UTC half-hour boundary" in error for error in errors))

        valid_document = copy.deepcopy(BASE_QUEUE)
        valid_document["posts"] = [approved_post(publish_at="2026-12-12T10:30:00Z")]
        self.assertEqual(validate_queue(valid_document), [])


class DuePostSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.queue = copy.deepcopy(BASE_QUEUE)
        self.queue["posts"] = [approved_post()]

    def test_selects_only_the_matching_utc_half_hour_slot(self) -> None:
        before_boundary = datetime(2026, 12, 12, 10, 29, 59, tzinfo=timezone.utc)
        self.assertEqual(select_due_post(self.queue, before_boundary)["post_id"], "telegram-tool-12")
        at_next_slot = datetime(2026, 12, 12, 10, 30, tzinfo=timezone.utc)
        self.assertIsNone(select_due_post(self.queue, at_next_slot))

    def test_selects_a_post_scheduled_at_minute_30(self) -> None:
        self.queue["posts"] = [approved_post(publish_at="2026-12-12T10:30:00Z")]
        now = datetime(2026, 12, 12, 10, 45, tzinfo=timezone.utc)
        self.assertEqual(select_due_post(self.queue, now)["post_id"], "telegram-tool-12")

    def test_does_not_catch_up_a_missed_slot(self) -> None:
        now = datetime(2026, 12, 12, 11, 0, tzinfo=timezone.utc)
        self.assertIsNone(select_due_post(self.queue, now))

    def test_dry_run_never_calls_telegram(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps(self.queue, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with mock.patch("publish_due_post.send_telegram", side_effect=AssertionError("must not send")) as send:
                with redirect_stdout(output):
                    result = main(
                        ["--queue", str(queue_path), "--now", "2026-12-12T10:15:00Z"]
                    )
            self.assertEqual(result, 0)
            send.assert_not_called()
            self.assertIn("DRY RUN", output.getvalue())
            self.assertIn("no Telegram request was made", output.getvalue())

    def test_manual_post_id_dry_run_never_calls_telegram(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps(self.queue, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with mock.patch("publish_due_post.send_telegram", side_effect=AssertionError("must not send")) as send:
                with redirect_stdout(output):
                    result = main(["--queue", str(queue_path), "--post-id", "telegram-tool-12"])
            self.assertEqual(result, 0)
            send.assert_not_called()
            self.assertIn("telegram-tool-12", output.getvalue())
            self.assertIn("no Telegram request was made", output.getvalue())

    def test_live_manual_post_id_sends_the_selected_approved_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps(self.queue, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with (
                mock.patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "TEST_TOKEN", "TELEGRAM_CHANNEL_ID": "@test"},
                ),
                mock.patch("publish_due_post.send_telegram", return_value=41) as send,
                redirect_stdout(output),
            ):
                result = main(
                    ["--queue", str(queue_path), "--live", "--post-id", "telegram-tool-12"]
                )
            self.assertEqual(result, 0)
            send.assert_called_once_with(self.queue["posts"][0]["text"], "TEST_TOKEN", "@test")
            self.assertIn("Published telegram-tool-12", output.getvalue())

    def test_unknown_manual_post_id_is_rejected_without_sending(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps(self.queue, ensure_ascii=False), encoding="utf-8")
            error_output = io.StringIO()
            with mock.patch("publish_due_post.send_telegram") as send:
                with redirect_stderr(error_output):
                    result = main(
                        ["--queue", str(queue_path), "--live", "--post-id", "unapproved-post"]
                    )
            self.assertEqual(result, 1)
            send.assert_not_called()
            self.assertIn("not present in the approved queue", error_output.getvalue())

    def test_post_id_cannot_be_combined_with_injected_test_time(self) -> None:
        error_output = io.StringIO()
        with mock.patch("publish_due_post.send_telegram") as send:
            with redirect_stderr(error_output):
                result = main(
                    [
                        "--post-id",
                        "telegram-tool-12",
                        "--now",
                        "2026-12-12T10:00:00Z",
                    ]
                )
        self.assertEqual(result, 2)
        send.assert_not_called()

    def test_live_mode_with_empty_queue_never_calls_telegram(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps(BASE_QUEUE, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with (
                mock.patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "TEST_TOKEN", "TELEGRAM_CHANNEL_ID": "@test"}),
                mock.patch("publish_due_post.send_telegram") as send,
                redirect_stdout(output),
            ):
                result = main(["--queue", str(queue_path), "--live"])
            self.assertEqual(result, 0)
            send.assert_not_called()
            self.assertIn("No approved post is scheduled", output.getvalue())

    def test_live_mode_cannot_use_an_injected_test_time(self) -> None:
        error_output = io.StringIO()
        with mock.patch("publish_due_post.send_telegram") as send:
            with redirect_stderr(error_output):
                result = main(["--live", "--now", "2026-12-12T10:00:00Z"])
        self.assertEqual(result, 2)
        send.assert_not_called()


class TelegramApiTests(unittest.TestCase):
    class FakeResponse:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def __enter__(self) -> "TelegramApiTests.FakeResponse":
            return self

        def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
            return None

        def read(self) -> bytes:
            return self.body

    def test_send_telegram_uses_api_response_but_is_mocked(self) -> None:
        response = self.FakeResponse(b'{"ok":true,"result":{"message_id":41}}')
        with mock.patch("urllib.request.urlopen", return_value=response) as open_url:
            message_id = send_telegram("hello", "TEST_BOT_TOKEN", "@test-channel")
        self.assertEqual(message_id, 41)
        request = open_url.call_args.args[0]
        self.assertIn("TEST_BOT_TOKEN", request.full_url)
        self.assertEqual(json.loads(request.data.decode("utf-8"))["chat_id"], "@test-channel")

    def test_network_failure_does_not_echo_token(self) -> None:
        token = "DO_NOT_PRINT_THIS_TEST_TOKEN"
        with mock.patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError(f"https://api.telegram.org/bot{token}/sendMessage"),
        ):
            with self.assertRaises(Exception) as raised:
                send_telegram("hello", token, "@test-channel")
        self.assertNotIn(token, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
