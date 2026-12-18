#!/usr/bin/env python3
"""Automatically publish newly added, approved Telegram queue posts over at most 3 hours.

This script is intended for the push-to-main workflow. Dry-run is the default;
network requests are made only with --live.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from publish_due_post import PublishError, send_telegram, send_telegram_photo
from validate_publish_queue import (
    AUTO_PUBLISH_MODE,
    DEFAULT_QUEUE,
    MAX_VERIFICATION_AGE_DAYS,
    get_publish_mode,
    parse_utc_datetime,
    validate_queue,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
REVISION_RE = re.compile(r"^[0-9a-f]{40,64}$")
AUTO_WINDOW = timedelta(hours=3)
EXPECTED_TOOL_PAIRS_PER_BATCH = 5
TOOL_PAIR_INTERVAL = timedelta(minutes=15)


def _queue_repo_path(queue_path: Path) -> str:
    try:
        return queue_path.resolve().relative_to(REPOSITORY_ROOT.resolve()).as_posix()
    except ValueError:
        raise PublishError("The queue path must be inside the checked-out repository.") from None


def _run_git(*args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=REPOSITORY_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        raise PublishError("Git is required to identify the queue upload revision.") from None
    if result.returncode != 0:
        raise PublishError("Could not read the queue upload revision from Git.")
    return result.stdout.strip()


def read_queue_at_revision(revision: str, queue_path: Path) -> dict[str, Any]:
    if not REVISION_RE.fullmatch(revision):
        raise PublishError("A valid base revision is required; the first branch push is not auto-published.")
    commit_exists = subprocess.run(
        ["git", "cat-file", "-e", f"{revision}^{{commit}}"],
        cwd=REPOSITORY_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if commit_exists.returncode != 0:
        raise PublishError("The base queue revision is not available in the checkout.")
    repo_path = _queue_repo_path(queue_path)
    result = subprocess.run(
        ["git", "show", f"{revision}:{repo_path}"],
        cwd=REPOSITORY_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # A queue file first introduced in this commit has no previous entries.
        exists = subprocess.run(
            ["git", "cat-file", "-e", f"{revision}:{repo_path}"],
            cwd=REPOSITORY_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        if exists.returncode != 0:
            return {"posts": []}
        raise PublishError("Could not read the previous Telegram queue revision.")
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise PublishError("The previous Telegram queue revision is not valid JSON.") from None
    if not isinstance(document, dict) or not isinstance(document.get("posts"), list):
        raise PublishError("The previous Telegram queue has an invalid structure.")
    return document


def parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise PublishError("The queue upload time must be an ISO timestamp with a timezone.") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PublishError("The queue upload time must have a timezone.")
    return parsed.astimezone(timezone.utc)


def get_revision_time(revision: str) -> datetime:
    if not REVISION_RE.fullmatch(revision):
        raise PublishError("A valid head revision is required to determine the upload time.")
    value = _run_git("show", "-s", "--format=%cI", revision)
    return parse_timestamp(value)


def newly_added_auto_posts(
    previous: dict[str, Any], current: dict[str, Any], *, batch_date: date | None = None
) -> list[dict[str, Any]]:
    previous_posts = previous.get("posts", [])
    current_posts = current.get("posts", [])
    if not isinstance(previous_posts, list) or not isinstance(current_posts, list):
        raise PublishError("The Telegram queue must contain a posts array.")
    previous_ids = {
        post.get("post_id")
        for post in previous_posts
        if isinstance(post, dict) and isinstance(post.get("post_id"), str)
    }
    eligible_date = batch_date.isoformat() if isinstance(batch_date, date) else None
    selected: list[dict[str, Any]] = []
    for post in current_posts:
        if not isinstance(post, dict) or get_publish_mode(post) != AUTO_PUBLISH_MODE:
            continue
        if post.get("delivery_state") == "confirmed_published":
            continue
        if eligible_date is not None and post.get("batch_date") != eligible_date:
            continue
        post_id = post.get("post_id")
        is_new = post_id not in previous_ids
        is_deferred_for_today = (
            eligible_date is not None
            and post.get("delivery_state") == "held_for_next_utc_day"
            and post.get("batch_date") == eligible_date
        )
        if is_new or is_deferred_for_today:
            selected.append(post)
    return selected


def _validate_auto_post_freshness(posts: list[dict[str, Any]], uploaded_at: datetime) -> None:
    for post in posts:
        post_id = post.get("post_id", "unknown")
        try:
            batch_day = date.fromisoformat(post["batch_date"])
        except (KeyError, TypeError, ValueError):
            raise PublishError(f"{post_id}: batch_date must be a valid UTC date.") from None
        if batch_day != uploaded_at.astimezone(timezone.utc).date():
            raise PublishError(f"{post_id}: batch_date must match the UTC queue upload date.")
        try:
            verified_at = date.fromisoformat(post["verified_at"])
        except (KeyError, TypeError, ValueError):
            raise PublishError(f"{post_id}: verified_at must be a valid date.") from None
        age_days = (uploaded_at.date() - verified_at).days
        if age_days < 0:
            raise PublishError(f"{post_id}: verified_at cannot be after the queue upload time.")
        if age_days > MAX_VERIFICATION_AGE_DAYS:
            raise PublishError(
                f"{post_id}: research is more than {MAX_VERIFICATION_AGE_DAYS} days old; re-verify before upload."
            )

        approval = post.get("approval")
        approved_at = parse_utc_datetime(approval.get("approved_at")) if isinstance(approval, dict) else None
        if approved_at is None or approved_at > uploaded_at:
            raise PublishError(f"{post_id}: a valid approval timestamp at or before upload is required.")


def _group_posts_by_tool(posts: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    groups: dict[int, list[dict[str, Any]]] = {}
    for post in posts:
        tool_id = post.get("tool_id")
        if isinstance(tool_id, bool) or not isinstance(tool_id, int):
            raise PublishError("Every auto-publish post must have an integer tool_id.")
        group = groups.setdefault(tool_id, [])
        group.append(post)
        if len(group) > 2:
            raise PublishError(f"Tool {tool_id} has more than one guide/practice pair in this batch.")

    ordered_groups = list(groups.values())
    for group in ordered_groups:
        if len(group) != 2:
            raise PublishError(
                f"Tool {group[0]['tool_id']} must have exactly one guide and one practice post in a new batch."
            )
        post_types = [post.get("post_type") for post in group]
        if post_types.count("guide") != 1 or post_types.count("practice") != 1:
            raise PublishError(
                f"Tool {group[0]['tool_id']} must have exactly one guide and one practice post."
            )
        group.sort(key=lambda post: 0 if post.get("post_type") == "guide" else 1)
    return ordered_groups


def plan_send_times(
    posts: list[dict[str, Any]], uploaded_at: datetime, now: datetime
) -> list[tuple[dict[str, Any], datetime]]:
    if uploaded_at.tzinfo is None or uploaded_at.utcoffset() is None:
        raise ValueError("uploaded_at must be timezone-aware")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not posts:
        return []

    uploaded_at = uploaded_at.astimezone(timezone.utc)
    now = now.astimezone(timezone.utc)
    if uploaded_at > now + timedelta(minutes=5):
        raise PublishError("The queue upload timestamp is unexpectedly in the future; no posts will be sent.")
    deadline = uploaded_at + AUTO_WINDOW
    if now >= deadline:
        raise PublishError("The three-hour auto-publish window has expired; no late catch-up will be sent.")

    tool_groups = _group_posts_by_tool(posts)
    if len(tool_groups) != EXPECTED_TOOL_PAIRS_PER_BATCH:
        raise PublishError(
            f"A new educational batch must contain exactly {EXPECTED_TOOL_PAIRS_PER_BATCH} tool pairs "
            f"({EXPECTED_TOOL_PAIRS_PER_BATCH * 2} posts); no messages will be sent."
        )
    start_at = max(uploaded_at, now)
    last_group_at = start_at + TOOL_PAIR_INTERVAL * (len(tool_groups) - 1)
    if last_group_at >= deadline:
        raise PublishError(
            "The full batch cannot fit at 15-minute tool-pair intervals inside the remaining three-hour window; "
            "no posts will be sent."
        )

    plan: list[tuple[dict[str, Any], datetime]] = []
    for group_index, group in enumerate(tool_groups):
        group_at = start_at + TOOL_PAIR_INTERVAL * group_index
        plan.extend((post, group_at) for post in group)
    return plan


def dispatch_batch(
    posts: list[dict[str, Any]],
    uploaded_at: datetime,
    bot_token: str,
    channel_id: str,
    *,
    now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    sleep_fn: Callable[[float], None] = time.sleep,
    send_fn: Callable[..., int | None] = send_telegram,
    send_photo_fn: Callable[[str, str, str, str, str | None], int | None] = send_telegram_photo,
) -> list[int | None]:
    plan = plan_send_times(posts, uploaded_at, now_fn())
    deadline = uploaded_at.astimezone(timezone.utc) + AUTO_WINDOW
    sent_ids: list[int | None] = []

    for post, target_at in plan:
        delay = (target_at - now_fn().astimezone(timezone.utc)).total_seconds()
        if delay > 0:
            sleep_fn(delay)
        if now_fn().astimezone(timezone.utc) >= deadline:
            raise PublishError("The three-hour auto-publish window expired before the remaining posts could be sent.")
        if post.get("photo_path") is not None:
            message_id = send_photo_fn(
                post["photo_path"],
                post["photo_caption"],
                bot_token,
                channel_id,
                post["photo_sha256"],
            )
        else:
            message_id = send_fn(
                post["text"],
                bot_token,
                channel_id,
                preview_url=post["official_url"],
            )
        sent_ids.append(message_id)
        suffix = "" if message_id is None else f" (Telegram message id {message_id})"
        print(f"Published {post['post_id']} to the configured Telegram channel{suffix}.")

    return sent_ids


def _load_current_queue(queue_path: Path) -> dict[str, Any]:
    try:
        document = json.loads(queue_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise PublishError("Cannot read the current Telegram queue.") from None
    errors = validate_queue(document)
    if errors:
        raise PublishError("Queue validation failed: " + "; ".join(errors))
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument("--base-sha", required=True, help="Queue commit's parent revision.")
    parser.add_argument("--head-sha", required=True, help="Commit that uploaded the queue changes.")
    parser.add_argument("--uploaded-at", help="GitHub push timestamp; falls back to the commit timestamp.")
    parser.add_argument("--now", help="UTC time override for dry-run planning only.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Publish the newly added approved batch through Telegram. Omit for dry-run.",
    )
    args = parser.parse_args(argv)

    if args.live and args.now:
        print("ERROR: --now is only allowed in dry-run mode.", file=sys.stderr)
        return 2
    if not REVISION_RE.fullmatch(args.base_sha):
        print("ERROR: a valid base SHA is required; no messages were sent.", file=sys.stderr)
        return 2
    if not REVISION_RE.fullmatch(args.head_sha):
        print("ERROR: a valid head SHA is required; no messages were sent.", file=sys.stderr)
        return 2
    if args.base_sha == "0" * len(args.base_sha):
        print("Initial branch push detected; refusing to auto-publish the full queue.")
        return 0

    try:
        current_queue = _load_current_queue(args.queue)
        previous_queue = read_queue_at_revision(args.base_sha, args.queue)
        uploaded_at = parse_timestamp(args.uploaded_at) if args.uploaded_at else get_revision_time(args.head_sha)
        posts = newly_added_auto_posts(previous_queue, current_queue, batch_date=uploaded_at.date())
        if not posts:
            print("No newly added or eligible held auto-publish posts; no Telegram request was made.")
            return 0

        _validate_auto_post_freshness(posts, uploaded_at)
        if args.now:
            now = parse_utc_datetime(args.now)
            if now is None:
                print("ERROR: --now must be a UTC ISO timestamp ending in Z.", file=sys.stderr)
                return 2
        else:
            now = datetime.now(timezone.utc)
        plan = plan_send_times(posts, uploaded_at, now)

        if not args.live:
            print(
                f"DRY RUN: {len(plan)} newly added approved post(s) are planned inside the three-hour window; "
                "no Telegram request was made."
            )
            for post, target_at in plan:
                print(f"- {post['post_id']} at {target_at.isoformat().replace('+00:00', 'Z')}")
            return 0

        bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
        channel_id = os.environ.get("TELEGRAM_CHANNEL_ID", "")
        if not bot_token or not channel_id:
            raise PublishError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL_ID are required for live auto-publishing.")
        dispatch_batch(posts, uploaded_at, bot_token, channel_id)
    except (PublishError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
