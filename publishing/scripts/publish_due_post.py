#!/usr/bin/env python3
"""Send one explicitly approved Telegram post, scheduled or manually selected.

Dry-run is the default. The script never sends unless called with --live.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from validate_publish_queue import AUTO_PUBLISH_MODE, DEFAULT_QUEUE, SLOT_INTERVAL_MINUTES, get_publish_mode, parse_utc_datetime, validate_queue


class PublishError(Exception):
    """Safe-to-display publishing failure; never includes request credentials."""


def select_due_post(queue: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    utc_now = now.astimezone(timezone.utc)
    slot_minute = (utc_now.minute // SLOT_INTERVAL_MINUTES) * SLOT_INTERVAL_MINUTES
    slot = utc_now.replace(minute=slot_minute, second=0, microsecond=0)
    matches = [
        post
        for post in queue["posts"]
        if get_publish_mode(post) != AUTO_PUBLISH_MODE
        and parse_utc_datetime(post.get("publish_at")) == slot
    ]
    if len(matches) > 1:
        raise ValueError(f"more than one approved post is scheduled for this UTC {SLOT_INTERVAL_MINUTES}-minute slot")
    return matches[0] if matches else None


def select_approved_post(queue: dict[str, Any], post_id: str) -> dict[str, Any] | None:
    matches = [
        post
        for post in queue["posts"]
        if post["post_id"] == post_id and get_publish_mode(post) != AUTO_PUBLISH_MODE
    ]
    if len(matches) > 1:
        raise ValueError("post_id matches more than one queue entry")
    return matches[0] if matches else None


def send_telegram(text: str, bot_token: str, channel_id: str, timeout: int = 20) -> int | None:
    if not bot_token or not channel_id:
        raise PublishError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL_ID are required for a live send.")

    # Telegram's Bot API uses the token in the endpoint path. Never log this URL or
    # print the underlying urllib exception, which may include the request URL.
    endpoint = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    body = json.dumps(
        {"chat_id": channel_id, "text": text, "disable_web_page_preview": True},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_body = response.read()
    except urllib.error.HTTPError as exc:
        raise PublishError(f"Telegram returned HTTP {exc.code}; response details were suppressed.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise PublishError("Telegram request failed; network details were suppressed.") from None

    try:
        result = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PublishError("Telegram returned an unreadable response; response details were suppressed.") from None

    if not isinstance(result, dict) or result.get("ok") is not True:
        raise PublishError("Telegram did not confirm the message; response details were suppressed.")

    message = result.get("result")
    message_id = message.get("message_id") if isinstance(message, dict) else None
    if isinstance(message_id, bool) or not isinstance(message_id, int):
        return None
    return message_id


def _load_queue(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PublishError(f"Cannot read the publish queue: {exc}") from None

    errors = validate_queue(document)
    if errors:
        raise PublishError("Queue validation failed: " + "; ".join(errors))
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, default=DEFAULT_QUEUE)
    parser.add_argument(
        "--now",
        help="UTC timestamp for dry-run selection only (e.g. 2026-12-14T12:12:00Z).",
    )
    parser.add_argument(
        "--post-id",
        help="Select this approved queue entry for a manual run; live send still requires --live.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Send the selected post through Telegram Bot API. Omit for a no-network dry run.",
    )
    args = parser.parse_args(argv)

    if args.live and args.now:
        print("ERROR: --now is only allowed in dry-run mode.", file=sys.stderr)
        return 2
    if args.post_id and args.now:
        print("ERROR: --now cannot be combined with --post-id.", file=sys.stderr)
        return 2

    now = datetime.now(timezone.utc)
    if args.now:
        parsed_now = parse_utc_datetime(args.now)
        if parsed_now is None:
            print("ERROR: --now must be a UTC ISO timestamp ending in Z.", file=sys.stderr)
            return 2
        now = parsed_now

    try:
        queue = _load_queue(args.queue)
        post = (
            select_approved_post(queue, args.post_id)
            if args.post_id
            else select_due_post(queue, now)
        )
    except (PublishError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if post is None:
        if args.post_id:
            print("ERROR: the requested post_id is not present in the approved queue.", file=sys.stderr)
            return 1
        print(f"No approved post is scheduled for this UTC {SLOT_INTERVAL_MINUTES}-minute slot; no Telegram request was made.")
        return 0

    if not args.live:
        selection = "selected for manual dispatch" if args.post_id else "due"
        print(
            f"DRY RUN: {post['post_id']} ({post['tool_name']}) is {selection}; "
            "no Telegram request was made."
        )
        return 0

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    channel_id = os.environ.get("TELEGRAM_CHANNEL_ID", "")
    try:
        message_id = send_telegram(post["text"], bot_token, channel_id)
    except PublishError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    suffix = "" if message_id is None else f" (Telegram message id {message_id})"
    print(f"Published {post['post_id']} to the configured Telegram channel{suffix}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
