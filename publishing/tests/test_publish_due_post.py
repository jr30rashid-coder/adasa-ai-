from __future__ import annotations

import copy
import hashlib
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

from publish_due_post import PublishError, main, select_due_post, send_telegram, send_telegram_photo  # noqa: E402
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


def approved_photo_post(post_id: str = "telegram-photo-post") -> dict[str, object]:
    image_path = "publishing/assets/telegram_tools_2026-12-14/claude-code.png"
    image_bytes = (Path(__file__).resolve().parents[2] / image_path).read_bytes()
    post = approved_post(post_id)
    del post["text"]
    post.update(
        {
            "photo_path": image_path,
            "photo_sha256": hashlib.sha256(image_bytes).hexdigest(),
            "photo_caption": "رسمة توضيحية تعليمية مع مصدر رسمي: https://agpt.co/",
            "visual_type": "illustration",
            "image_description": "رسم توضيحي مفاهيمي، وليس لقطة شاشة.",
        }
    )
    return post


class PublishQueueValidationTests(unittest.TestCase):
    def test_cancelled_photo_batch_stays_excluded_from_active_coding_tool_queue(self) -> None:
        document = json.loads(DEFAULT_QUEUE.read_text(encoding="utf-8"))
        tool_ids = [199, 709, 1263, 1567, 2390, 1880, 1583, 1723, 1502, 2180]
        active_posts = [post for post in document["posts"] if post.get("tool_id") in tool_ids]
        self.assertEqual([post["tool_id"] for post in active_posts], tool_ids)
        expected_ids = [
            "telegram-tool-199-retry-2026-12-16",
            *[f"telegram-tool-{tool_id}-edu-retry-2026-12-16" for tool_id in tool_ids[1:]],
        ]
        self.assertEqual([post["post_id"] for post in active_posts], expected_ids)
        self.assertEqual(
            [post["retry_of"] for post in active_posts],
            [f"telegram-tool-{tool_id}" for tool_id in tool_ids],
        )
        self.assertTrue(
            all(post["status"] == "approved" and post["approved_for_publication"] is True for post in active_posts)
        )
        self.assertTrue(all(post["batch_date"] == "2026-12-16" for post in active_posts))
        self.assertEqual(active_posts[0]["delivery_state"], "confirmed_published")
        self.assertEqual(active_posts[0]["delivery_workflow_run_id"], 49834140919)
        self.assertTrue(all(post["delivery_state"] == "confirmed_published" for post in active_posts[1:]))
        self.assertTrue(all(post["delivery_workflow_run_id"] == 49862791624 for post in active_posts[1:]))
        self.assertTrue(document["delivery_retry"]["confirmed_no_delivery_by_user"])
        self.assertEqual(document["daily_post_limit"], 10)
        self.assertEqual(document["daily_published_history"]["2026-12-14"]["count"], 10)

        previous_cancellation = next(
            item for item in document["cancelled_batches"]
            if item["batch_id"] == "telegram-photo-tools-2026-12-14"
        )
        self.assertEqual(len(previous_cancellation["cancelled_from_active_queue_post_ids"]), 10)
        self.assertEqual(len(previous_cancellation["delivery_unverified_post_ids"]), 9)
        self.assertFalse(
            {post["post_id"] for post in active_posts}
            & set(previous_cancellation["cancelled_from_active_queue_post_ids"])
        )
        self.assertEqual(
            previous_cancellation["user_confirmed_published_post_ids"],
            ["telegram-photo-claude-code-2026-12-14"],
        )

        superseded = next(
            item for item in document["cancelled_batches"]
            if item["batch_id"] == "telegram-coding-tools-short-captions-superseded-2026-12-16"
        )
        self.assertEqual(
            superseded["cancelled_from_active_queue_post_ids"],
            [f"telegram-tool-{tool_id}-retry-2026-12-16" for tool_id in tool_ids[1:]],
        )
        self.assertEqual(superseded["user_confirmed_published_post_ids"], [expected_ids[0]])
        self.assertEqual(
            document["educational_revision"]["new_post_ids"],
            expected_ids[1:],
        )
        self.assertEqual(document["educational_revision"]["prior_cancelled_workflow_run_id"], 49834140919)
        self.assertIn("new ten-post guide/practice batch", document["queue_scope_note"])
        self.assertEqual(validate_queue(document), [])

    def test_new_educational_batch_is_release_authorized_but_not_marked_published(self) -> None:
        document = json.loads(DEFAULT_QUEUE.read_text(encoding="utf-8"))
        batch = document["staged_educational_batch"]
        batch_ids = set(batch["post_ids"])
        batch_posts = [post for post in document["posts"] if post["post_id"] in batch_ids]

        self.assertEqual(batch["status"], "release_authorized_pending_merge")
        self.assertTrue(batch["user_confirmed_zero_deliveries_on_batch_date"])
        self.assertTrue(batch["user_confirmed_no_prior_publication_of_batch"])
        self.assertEqual(len(batch_posts), 10)
        self.assertEqual([post["post_id"] for post in batch_posts], batch["post_ids"])
        self.assertEqual(
            [post["tool_id"] for post in batch_posts],
            [9, 9, 24, 24, 21, 21, 26, 26, 64, 64],
        )
        self.assertEqual(
            [post["post_type"] for post in batch_posts],
            ["guide", "practice"] * 5,
        )
        self.assertTrue(
            all(
                post["status"] == "approved"
                and post["approved_for_publication"] is True
                and post["batch_date"] == batch["batch_date"]
                and post["approval"]["approved_at"] == batch["approved_at"]
                and "delivery_state" not in post
                for post in batch_posts
            )
        )
        approved_at = datetime.fromisoformat(batch["approved_at"].replace("Z", "+00:00"))
        self.assertEqual(approved_at.astimezone(timezone.utc).date().isoformat(), batch["batch_date"])
        self.assertEqual(validate_queue(document), [])

    def test_daily_post_limit_must_be_an_integer_ten(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        document["daily_post_limit"] = 10.0
        self.assertTrue(any("daily_post_limit must be 10" in error for error in validate_queue(document)))

    def test_unrecognized_delivery_state_is_reported_without_crashing(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_photo_post()
        post["publish_mode"] = "auto_within_3h"
        post.pop("publish_at", None)
        post["batch_date"] = "2026-12-12"
        post["delivery_state"] = []
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("delivery_state is not recognized" in error for error in errors))

    def test_cancelled_photo_batch_remains_unapproved_in_source_draft(self) -> None:
        document = json.loads(DEFAULT_QUEUE.read_text(encoding="utf-8"))
        source_path = DEFAULT_QUEUE.parents[1] / "drafts" / "telegram_photo_tools_2026-12-14.json"
        source = json.loads(source_path.read_text(encoding="utf-8"))
        active_ids = {post["post_id"] for post in document["posts"]}
        cancelled = next(
            item for item in document["cancelled_batches"]
            if item["batch_id"] == "telegram-photo-tools-2026-12-14"
        )
        self.assertTrue(active_ids.isdisjoint(cancelled["cancelled_from_active_queue_post_ids"]))
        self.assertEqual(len(source["posts"]), 10)
        self.assertTrue(
            all(post["status"] == "draft" and post["approved_for_publication"] is False for post in source["posts"])
        )
        descript = next(post for post in source["posts"] if post["tool_name"] == "Descript")
        self.assertEqual(descript["tool_id"], 9108)
        self.assertIsNone(descript.get("database_tool_id"))
        self.assertEqual(
            document["daily_published_history"]["2026-12-14"]["user_confirmed_post_ids"],
            ["telegram-photo-claude-code-2026-12-14"],
        )
        self.assertEqual(validate_queue(document), [])

    def test_approved_fresh_official_post_is_valid(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        document["posts"] = [approved_post()]
        self.assertEqual(validate_queue(document), [])

    def test_approved_photo_queue_entry_is_valid(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        document["posts"] = [approved_photo_post()]
        self.assertEqual(validate_queue(document), [])

    def test_photo_queue_requires_hash_and_truthful_caption(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_photo_post()
        post["photo_sha256"] = "0" * 64
        post["photo_caption"] = "تعليق لا يصف الصورة أو يذكر مصدرًا."
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("SHA-256 does not match" in error for error in errors))
        self.assertTrue(any("truthfully label its illustration" in error for error in errors))
        self.assertTrue(any("must include its official_url" in error for error in errors))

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

    def test_auto_batch_accepts_five_guide_practice_tool_pairs(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        posts: list[dict[str, object]] = []
        for tool_id in range(12, 17):
            guide = approved_post(f"telegram-tool-{tool_id}-guide")
            practice = approved_post(f"telegram-tool-{tool_id}-practice")
            for post, post_type in ((guide, "guide"), (practice, "practice")):
                post.pop("publish_at")
                post.update(
                    {
                        "tool_id": tool_id,
                        "tool_name": f"Tool {tool_id}",
                        "publish_mode": "auto_within_3h",
                        "batch_date": "2026-12-12",
                        "post_type": post_type,
                    }
                )
                posts.append(post)
        document["posts"] = posts
        self.assertEqual(validate_queue(document), [])

    def test_auto_batch_requires_five_distinct_tool_pairs(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        posts: list[dict[str, object]] = []
        for tool_id in range(12, 16):
            for post_type in ("guide", "practice"):
                post = approved_post(f"telegram-tool-{tool_id}-{post_type}")
                post.pop("publish_at")
                post.update(
                    {
                        "tool_id": tool_id,
                        "tool_name": f"Tool {tool_id}",
                        "publish_mode": "auto_within_3h",
                        "batch_date": "2026-12-12",
                        "post_type": post_type,
                    }
                )
                posts.append(post)
        document["posts"] = posts
        errors = validate_queue(document)
        self.assertTrue(any("exactly 5 tool pairs (10 posts)" in error for error in errors))

    def test_auto_batch_rejects_an_incomplete_guide_practice_pair(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        guide = approved_post("telegram-tool-12-guide")
        guide.pop("publish_at")
        guide.update(
            {
                "publish_mode": "auto_within_3h",
                "batch_date": "2026-12-12",
                "post_type": "guide",
            }
        )
        document["posts"] = [guide]
        errors = validate_queue(document)
        self.assertTrue(any("lone guide post" in error for error in errors))

    def test_auto_batch_rejects_duplicate_pair_roles(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        first = approved_post("telegram-tool-12-guide")
        second = approved_post("telegram-tool-12-practice")
        for post in (first, second):
            post.pop("publish_at")
            post.update({"publish_mode": "auto_within_3h", "batch_date": "2026-12-12"})
        first["post_type"] = "guide"
        second["post_type"] = "guide"
        document["posts"] = [first, second]
        errors = validate_queue(document)
        self.assertTrue(any("exactly one 'guide' and one 'practice'" in error for error in errors))

    def test_only_one_post_may_use_a_utc_12_minute_slot(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        first = approved_post("telegram-tool-12")
        second = approved_post("telegram-tool-14")
        second["tool_id"] = 14
        second["tool_name"] = "Chatbase"
        document["posts"] = [first, second]
        errors = validate_queue(document)
        self.assertTrue(any("duplicates an existing UTC 12-minute slot" in error for error in errors))

    def test_publish_time_must_be_on_a_utc_12_minute_boundary(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post(publish_at="2026-12-12T10:15:00Z")
        post["approval"]["approved_at"] = "2026-12-12T09:00:00Z"
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("12-minute boundary" in error for error in errors))

        valid_document = copy.deepcopy(BASE_QUEUE)
        valid_document["posts"] = [approved_post(publish_at="2026-12-12T10:12:00Z")]
        self.assertEqual(validate_queue(valid_document), [])


class DuePostSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.queue = copy.deepcopy(BASE_QUEUE)
        self.queue["posts"] = [approved_post()]

    def test_selects_only_the_matching_utc_12_minute_slot(self) -> None:
        before_boundary = datetime(2026, 12, 12, 10, 11, 59, tzinfo=timezone.utc)
        self.assertEqual(select_due_post(self.queue, before_boundary)["post_id"], "telegram-tool-12")
        at_next_slot = datetime(2026, 12, 12, 10, 12, tzinfo=timezone.utc)
        self.assertIsNone(select_due_post(self.queue, at_next_slot))

    def test_selects_a_post_scheduled_at_a_12_minute_slot(self) -> None:
        self.queue["posts"] = [approved_post(publish_at="2026-12-12T10:12:00Z")]
        now = datetime(2026, 12, 12, 10, 23, 59, tzinfo=timezone.utc)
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
                        ["--queue", str(queue_path), "--now", "2026-12-12T10:05:00Z"]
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
            send.assert_called_once_with(
                self.queue["posts"][0]["text"],
                "TEST_TOKEN",
                "@test",
                preview_url=self.queue["posts"][0]["official_url"],
            )
            self.assertIn("Published telegram-tool-12", output.getvalue())

    def test_live_manual_post_sends_approved_photo_caption_and_asset(self) -> None:
        photo_post = approved_photo_post()
        queue = copy.deepcopy(BASE_QUEUE)
        queue["posts"] = [photo_post]
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps(queue, ensure_ascii=False), encoding="utf-8")
            output = io.StringIO()
            with (
                mock.patch.dict(
                    "os.environ",
                    {"TELEGRAM_BOT_TOKEN": "TEST_TOKEN", "TELEGRAM_CHANNEL_ID": "@test"},
                ),
                mock.patch("publish_due_post.send_telegram_photo", return_value=42) as send_photo,
                mock.patch("publish_due_post.send_telegram") as send_text,
                redirect_stdout(output),
            ):
                result = main(["--queue", str(queue_path), "--live", "--post-id", photo_post["post_id"]])
        self.assertEqual(result, 0)
        send_photo.assert_called_once_with(
            photo_post["photo_path"],
            photo_post["photo_caption"],
            "TEST_TOKEN",
            "@test",
            expected_sha256=photo_post["photo_sha256"],
        )
        send_text.assert_not_called()
        self.assertIn("Published telegram-photo-post", output.getvalue())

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

    def test_send_telegram_enables_preview_for_the_official_url(self) -> None:
        response = self.FakeResponse(b'{"ok":true,"result":{"message_id":41}}')
        preview_url = "https://agpt.co/"
        with mock.patch("urllib.request.urlopen", return_value=response) as open_url:
            message_id = send_telegram(
                f"hello {preview_url}",
                "TEST_BOT_TOKEN",
                "@test-channel",
                preview_url=preview_url,
            )
        self.assertEqual(message_id, 41)
        request = open_url.call_args.args[0]
        self.assertIn("TEST_BOT_TOKEN", request.full_url)
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["chat_id"], "@test-channel")
        self.assertEqual(
            payload["link_preview_options"],
            {"is_disabled": False, "url": preview_url},
        )
        self.assertNotIn("disable_web_page_preview", payload)

    def test_send_telegram_photo_uses_multipart_and_api_response(self) -> None:
        post = approved_photo_post()
        image_bytes = (Path(__file__).resolve().parents[2] / post["photo_path"]).read_bytes()
        response = self.FakeResponse(b'{"ok":true,"result":{"message_id":52}}')
        with mock.patch("urllib.request.urlopen", return_value=response) as open_url:
            message_id = send_telegram_photo(
                post["photo_path"],
                post["photo_caption"],
                "TEST_BOT_TOKEN",
                "@test-channel",
                expected_sha256=post["photo_sha256"],
            )
        self.assertEqual(message_id, 52)
        request = open_url.call_args.args[0]
        self.assertIn("TEST_BOT_TOKEN", request.full_url)
        self.assertIn("sendPhoto", request.full_url)
        self.assertTrue(request.get_header("Content-type").startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="chat_id"', request.data)
        self.assertIn(b"@test-channel", request.data)
        self.assertIn(post["photo_caption"].encode("utf-8"), request.data)
        self.assertIn(b'filename="photo.png"', request.data)
        self.assertIn(image_bytes, request.data)

    def test_photo_upload_hash_mismatch_makes_no_request(self) -> None:
        post = approved_photo_post()
        with mock.patch("urllib.request.urlopen") as open_url:
            with self.assertRaisesRegex(PublishError, "SHA-256 does not match"):
                send_telegram_photo(
                    post["photo_path"],
                    post["photo_caption"],
                    "TEST_BOT_TOKEN",
                    "@test-channel",
                    expected_sha256="0" * 64,
                )
        open_url.assert_not_called()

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
