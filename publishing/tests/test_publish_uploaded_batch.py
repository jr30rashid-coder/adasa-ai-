from __future__ import annotations

import copy
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from publish_uploaded_batch import (  # noqa: E402
    PublishError,
    dispatch_batch,
    get_revision_time,
    main,
    _validate_auto_post_freshness,
    newly_added_auto_posts,
    plan_send_times,
)
from publish_due_post import select_due_post  # noqa: E402
from validate_publish_queue import validate_queue  # noqa: E402


BASE_QUEUE = {
    "schema_version": 1,
    "campaign": "Test queue",
    "platform": "telegram",
    "timezone": "UTC",
    "source_snapshot": {
        "file_name": "test-sources.md",
        "sha256": "a" * 64,
        "audit_date": "2026-12-12",
    },
    "posts": [],
}


def approved_post(post_id: str, tool_id: int = 1) -> dict[str, object]:
    return {
        "post_id": post_id,
        "tool_id": tool_id,
        "tool_name": "Example tool",
        "status": "approved",
        "approved_for_publication": True,
        "verified_at": "2026-12-12",
        "publish_mode": "auto_within_3h",
        "batch_date": "2026-12-12",
        "approval": {
            "approved_by": "owner",
            "approved_at": "2026-12-12T09:00:00Z",
            "approval_ref": "upload-batch-authorization",
        },
        "research_ref": "publishing/research/test.md",
        "official_url": "https://example.com/",
        "source_urls": ["https://example.com/docs"],
        "text": "مقارنة توضيحية. المصدر الرسمي: https://example.com/",
    }


def guide_practice_pair(tool_id: int, batch_prefix: str = "tool") -> list[dict[str, object]]:
    guide = approved_post(f"{batch_prefix}-{tool_id}-guide", tool_id)
    practice = approved_post(f"{batch_prefix}-{tool_id}-practice", tool_id)
    guide["post_type"] = "guide"
    practice["post_type"] = "practice"
    return [guide, practice]


class UploadBatchSelectionTests(unittest.TestCase):
    def test_commit_timestamp_is_parsed_as_the_upload_time_fallback(self) -> None:
        with mock.patch("publish_uploaded_batch._run_git", return_value="2026-12-16T15:30:00+00:00"):
            self.assertEqual(
                get_revision_time("a" * 40),
                datetime(2026, 12, 16, 15, 30, tzinfo=timezone.utc),
            )

    def test_publish_workflow_avoids_non_iso_repository_pushed_at(self) -> None:
        workflow_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "publish-telegram-hourly.yml"
        workflow = workflow_path.read_text(encoding="utf-8")
        self.assertIn('HEAD_SHA: ${{ github.sha }}', workflow)
        self.assertNotIn('github.event.repository.pushed_at', workflow)
        self.assertNotIn('--uploaded-at', workflow)

    def test_only_new_auto_mode_ids_are_selected(self) -> None:
        previous = {"posts": [{"post_id": "existing"}]}
        current = {
            "posts": [
                {"post_id": "existing", "publish_mode": "auto_within_3h"},
                {"post_id": "new-scheduled", "publish_mode": "scheduled"},
                {"post_id": "new-auto", "publish_mode": "auto_within_3h"},
            ]
        }
        self.assertEqual(
            [post["post_id"] for post in newly_added_auto_posts(previous, current)],
            ["new-auto"],
        )

    def test_held_auto_posts_resume_only_on_their_assigned_utc_date(self) -> None:
        previous = {"posts": [{"post_id": "held-15"}, {"post_id": "confirmed-15"}]}
        held = approved_post("held-15")
        held.update({"batch_date": "2026-12-15", "delivery_state": "held_for_next_utc_day"})
        confirmed = approved_post("confirmed-15", 2)
        confirmed.update({"batch_date": "2026-12-15", "delivery_state": "confirmed_published"})
        future = approved_post("held-16", 3)
        future.update({"batch_date": "2026-12-16", "delivery_state": "held_for_next_utc_day"})
        current = {"posts": [held, confirmed, future]}
        self.assertEqual(
            [post["post_id"] for post in newly_added_auto_posts(previous, current, batch_date=date(2026, 12, 15))],
            ["held-15"],
        )
        self.assertEqual(newly_added_auto_posts(previous, current, batch_date=date(2026, 12, 14)), [])

    def test_auto_entry_is_valid_without_manual_publish_at(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post("auto-1")
        document["posts"] = [post]
        self.assertEqual(validate_queue(document), [])

    def test_auto_entry_cannot_also_have_a_publish_at_time(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post("auto-1")
        post["publish_at"] = "2026-12-12T10:00:00Z"
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("publish_at must be omitted" in error for error in errors))

    def test_new_untimed_entry_defaults_to_auto_mode(self) -> None:
        previous = {"posts": []}
        post = approved_post("auto-implicit")
        post.pop("publish_mode")
        current = copy.deepcopy(BASE_QUEUE)
        current["posts"] = [post]
        self.assertEqual(validate_queue(current), [])
        self.assertEqual(newly_added_auto_posts(previous, current), [post])

    def test_multiple_official_domains_are_supported_for_comparisons(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post("comparison-1")
        post["official_urls"] = ["https://example.com/", "https://second.example.org/"]
        post["source_urls"] = ["https://example.com/docs", "https://second.example.org/pricing"]
        post["text"] += " المنافس: https://second.example.org/"
        document["posts"] = [post]
        self.assertEqual(validate_queue(document), [])

    def test_unlisted_domain_is_still_rejected_for_comparison(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        post = approved_post("comparison-1")
        post["official_urls"] = ["https://example.com/", "https://second.example.org/"]
        post["text"] += " رابط غير معتمد: https://outside.example.net/"
        document["posts"] = [post]
        errors = validate_queue(document)
        self.assertTrue(any("non-official link" in error for error in errors))

    def test_legacy_slot_selector_ignores_auto_entries(self) -> None:
        queue = copy.deepcopy(BASE_QUEUE)
        post = approved_post("auto-1")
        queue["posts"] = [post]
        now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        self.assertIsNone(select_due_post(queue, now))

    def test_auto_batch_rejects_stale_research(self) -> None:
        post = approved_post("auto-1")
        post["verified_at"] = "2026-11-11"
        uploaded_at = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        with self.assertRaisesRegex(PublishError, "more than 30 days old"):
            _validate_auto_post_freshness([post], uploaded_at)

    def test_auto_batch_rejects_approval_after_upload(self) -> None:
        post = approved_post("auto-1")
        post["approval"]["approved_at"] = "2026-12-12T10:01:00Z"
        uploaded_at = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        with self.assertRaisesRegex(PublishError, "at or before upload"):
            _validate_auto_post_freshness([post], uploaded_at)

    def test_auto_batch_rejects_batch_date_not_equal_to_upload_utc_date(self) -> None:
        post = approved_post("auto-1")
        post["batch_date"] = "2026-12-13"
        uploaded_at = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        with self.assertRaisesRegex(PublishError, "batch_date must match"):
            _validate_auto_post_freshness([post], uploaded_at)

    def test_queue_daily_cap_counts_scheduled_auto_and_published_history(self) -> None:
        document = copy.deepcopy(BASE_QUEUE)
        document["daily_published_history"] = {
            "2026-12-12": {"count": 9, "note": "Nine previously published posts."}
        }
        document["posts"] = [approved_post("auto-1", 1)]
        self.assertEqual(validate_queue(document), [])
        document["posts"].append(approved_post("auto-2", 2))
        errors = validate_queue(document)
        self.assertTrue(any("above the daily limit of 10" in error for error in errors))


class UploadBatchTimingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.uploaded_at = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)

    def test_batch_uses_15_minute_intervals_between_tool_pairs(self) -> None:
        posts = [post for tool_id in range(1, 6) for post in guide_practice_pair(tool_id, "timed")]
        now = self.uploaded_at
        plan = plan_send_times(posts, self.uploaded_at, now)
        self.assertEqual(len(plan), 10)
        self.assertEqual(plan[0][1], self.uploaded_at)
        self.assertEqual(plan[-1][1], self.uploaded_at + timedelta(minutes=60))
        self.assertLess(plan[-1][1], self.uploaded_at + timedelta(hours=3))

    def test_guide_and_practice_posts_are_sent_together_before_next_tool(self) -> None:
        posts = []
        for tool_id in range(1, 6):
            guide, practice = guide_practice_pair(tool_id)
            posts.extend([practice, guide])

        plan = plan_send_times(posts, self.uploaded_at, self.uploaded_at)
        self.assertEqual(len(plan), 10)
        for pair_index in range(5):
            guide_post, guide_time = plan[pair_index * 2]
            practice_post, practice_time = plan[pair_index * 2 + 1]
            pair_time = self.uploaded_at + timedelta(minutes=15 * pair_index)
            self.assertEqual(guide_post["post_type"], "guide")
            self.assertEqual(practice_post["post_type"], "practice")
            self.assertEqual(guide_post["tool_id"], practice_post["tool_id"])
            self.assertEqual(guide_time, pair_time)
            self.assertEqual(practice_time, pair_time)

    def test_late_workflow_replans_only_inside_remaining_window(self) -> None:
        posts = [post for tool_id in range(1, 6) for post in guide_practice_pair(tool_id, "late")]
        now = self.uploaded_at + timedelta(hours=1)
        plan = plan_send_times(posts, self.uploaded_at, now)
        expected_times = [now + timedelta(minutes=15 * pair_index) for pair_index in range(5) for _ in range(2)]
        self.assertEqual([when for _post, when in plan], expected_times)

    def test_expired_batch_is_not_caught_up(self) -> None:
        posts = guide_practice_pair(1, "expired")
        now = self.uploaded_at + timedelta(hours=3)
        with self.assertRaisesRegex(PublishError, "window has expired"):
            plan_send_times(posts, self.uploaded_at, now)

    def test_batch_that_cannot_fit_is_rejected_before_any_message(self) -> None:
        posts = [post for tool_id in range(1, 6) for post in guide_practice_pair(tool_id, "late-fit")]
        now = self.uploaded_at + timedelta(hours=2, minutes=15)
        send_fn = mock.Mock()
        with self.assertRaisesRegex(PublishError, "cannot fit at 15-minute tool-pair intervals"):
            dispatch_batch(
                posts,
                self.uploaded_at,
                "TEST_TOKEN",
                "@test",
                now_fn=lambda: now,
                send_fn=send_fn,
            )
        send_fn.assert_not_called()

    def test_incomplete_tool_pair_is_rejected_before_any_message(self) -> None:
        send_fn = mock.Mock()
        with self.assertRaisesRegex(PublishError, "exactly one guide and one practice post"):
            dispatch_batch(
                [approved_post("single-auto-post")],
                self.uploaded_at,
                "TEST_TOKEN",
                "@test",
                now_fn=lambda: self.uploaded_at,
                send_fn=send_fn,
            )
        send_fn.assert_not_called()

    def test_new_daily_batch_requires_exactly_five_tool_pairs(self) -> None:
        send_fn = mock.Mock()
        with self.assertRaisesRegex(PublishError, "exactly 5 tool pairs \(10 posts\)"):
            dispatch_batch(
                guide_practice_pair(1, "one-pair"),
                self.uploaded_at,
                "TEST_TOKEN",
                "@test",
                now_fn=lambda: self.uploaded_at,
                send_fn=send_fn,
            )
        send_fn.assert_not_called()

    def test_live_dispatch_sleeps_between_tool_pairs_and_sends_in_order(self) -> None:
        posts = [post for tool_id in range(1, 6) for post in guide_practice_pair(tool_id, "live")]
        clock = {"now": self.uploaded_at}
        sleeps: list[float] = []
        sent: list[tuple[str, datetime, str]] = []

        def now_fn() -> datetime:
            return clock["now"]

        def sleep_fn(seconds: float) -> None:
            sleeps.append(seconds)
            clock["now"] += timedelta(seconds=seconds)

        def send_fn(text: str, token: str, channel: str, *, preview_url: str) -> int:
            sent.append((text, clock["now"], preview_url))
            self.assertEqual(token, "TEST_TOKEN")
            self.assertEqual(channel, "@test")
            return len(sent)

        with redirect_stdout(io.StringIO()):
            result = dispatch_batch(
                posts,
                self.uploaded_at,
                "TEST_TOKEN",
                "@test",
                now_fn=now_fn,
                sleep_fn=sleep_fn,
                send_fn=send_fn,
            )
        self.assertEqual(result, list(range(1, 11)))
        self.assertEqual(len(sent), 10)
        expected_times = [
            self.uploaded_at + timedelta(minutes=15 * pair_index)
            for pair_index in range(5)
            for _ in range(2)
        ]
        self.assertEqual([when for _text, when, _url in sent], expected_times)
        self.assertEqual([url for _text, _when, url in sent], [post["official_url"] for post in posts])
        self.assertEqual(sleeps, [900.0] * 4)

    def test_batch_dispatch_sends_photo_posts_with_photo_callback(self) -> None:
        post, practice = guide_practice_pair(1, "auto-photo")
        del post["text"]
        post.update(
            {
                "photo_path": "publishing/assets/telegram_tools_2026-12-14/claude-code.png",
                "photo_caption": "رسمة توضيحية. https://example.com/",
                "photo_sha256": "a" * 64,
            }
        )
        posts = [post, practice]
        posts.extend(post for tool_id in range(2, 6) for post in guide_practice_pair(tool_id, "auto-photo"))
        calls: list[tuple[object, ...]] = []
        text_calls: list[tuple[str, str]] = []
        clock = {"now": self.uploaded_at}

        def photo_send(path: str, caption: str, token: str, channel: str, digest: str | None) -> int:
            calls.append((path, caption, token, channel, digest))
            return 77

        def text_send(text: str, token: str, channel: str, *, preview_url: str) -> int:
            text_calls.append((text, preview_url))
            return 77 + len(text_calls)

        with redirect_stdout(io.StringIO()):
            result = dispatch_batch(
                posts,
                self.uploaded_at,
                "TEST_TOKEN",
                "@test",
                now_fn=lambda: clock["now"],
                sleep_fn=lambda _seconds: None,
                send_fn=text_send,
                send_photo_fn=photo_send,
            )
        self.assertEqual(result, [77, *range(78, 87)])
        self.assertEqual(
            calls,
            [
                (
                    post["photo_path"],
                    post["photo_caption"],
                    "TEST_TOKEN",
                    "@test",
                    "a" * 64,
                )
            ],
        )
        self.assertEqual(len(text_calls), 9)
        self.assertEqual(text_calls[0], (practice["text"], practice["official_url"]))

    def test_cancelled_empty_queue_live_push_makes_no_telegram_request(self) -> None:
        current = copy.deepcopy(BASE_QUEUE)
        current["posts"] = []
        previous = copy.deepcopy(BASE_QUEUE)
        previous["posts"] = [{"post_id": "cancelled-photo"}]
        output = io.StringIO()
        args = [
            "--base-sha",
            "a" * 40,
            "--head-sha",
            "b" * 40,
            "--uploaded-at",
            "2026-12-12T10:00:00Z",
            "--live",
        ]
        with (
            mock.patch("publish_uploaded_batch._load_current_queue", return_value=current),
            mock.patch("publish_uploaded_batch.read_queue_at_revision", return_value=previous),
            mock.patch("publish_uploaded_batch.send_telegram", side_effect=AssertionError("must not send")) as send,
            mock.patch("publish_uploaded_batch.send_telegram_photo", side_effect=AssertionError("must not send")) as send_photo,
            redirect_stdout(output),
        ):
            result = main(args)
        self.assertEqual(result, 0)
        send.assert_not_called()
        send_photo.assert_not_called()
        self.assertIn("No newly added or eligible held auto-publish posts", output.getvalue())

    def test_dry_run_never_sends_to_telegram(self) -> None:
        current = copy.deepcopy(BASE_QUEUE)
        current["posts"] = [post for tool_id in range(1, 6) for post in guide_practice_pair(tool_id, "dry-run")]
        previous = copy.deepcopy(BASE_QUEUE)
        output = io.StringIO()
        args = [
            "--base-sha",
            "a" * 40,
            "--head-sha",
            "b" * 40,
            "--now",
            "2026-12-12T10:00:00Z",
        ]
        with (
            mock.patch("publish_uploaded_batch._load_current_queue", return_value=current),
            mock.patch("publish_uploaded_batch.read_queue_at_revision", return_value=previous),
            mock.patch("publish_uploaded_batch.get_revision_time", return_value=self.uploaded_at),
            mock.patch("publish_uploaded_batch.send_telegram", side_effect=AssertionError("must not send")) as send,
            redirect_stdout(output),
        ):
            result = main(args)
        self.assertEqual(result, 0)
        send.assert_not_called()
        self.assertIn("DRY RUN", output.getvalue())
        self.assertIn("no Telegram request was made", output.getvalue())
        self.assertIn("dry-run-1-guide", output.getvalue())

    def test_live_mode_rejects_a_test_time_override(self) -> None:
        error = io.StringIO()
        with redirect_stdout(io.StringIO()), mock.patch("publish_uploaded_batch.send_telegram") as send:
            with mock.patch("sys.stderr", error):
                result = main(
                    [
                        "--base-sha",
                        "a" * 40,
                        "--head-sha",
                        "b" * 40,
                        "--live",
                        "--now",
                        "2026-12-12T10:00:00Z",
                    ]
                )
        self.assertEqual(result, 2)
        send.assert_not_called()
        self.assertIn("only allowed in dry-run", error.getvalue())


if __name__ == "__main__":
    unittest.main()
