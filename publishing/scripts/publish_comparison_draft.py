#!/usr/bin/env python3
"""Dry-run or publish one explicitly selected Telegram comparison draft.

This is a manual-only path. It never changes the draft bundle's approval fields,
never selects by schedule, and sends only when invoked with --live.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from validate_drafts import is_https_url, telegram_lengths, validate_document

DEFAULT_BUNDLE = Path(__file__).resolve().parents[1] / "drafts" / "telegram_comparison_posts_2026-12-12.json"
EXPECTED_POSTS: dict[str, tuple[int, str]] = {
    "telegram-comparison-autogpt-vs-n8n-2026-12-12": (9001, "AutoGPT × n8n"),
    "telegram-comparison-chatbase-vs-fin-2026-12-12": (9002, "Chatbase × Fin"),
    "telegram-comparison-machined-vs-byword-2026-12-12": (9003, "Machined × Byword"),
    "telegram-comparison-davinci-resolve-vs-premiere-2026-12-12": (9004, "DaVinci Resolve × Adobe Premiere"),
    "telegram-comparison-luma-vs-runway-2026-12-12": (9005, "Luma × Runway"),
}
ALL_TOOL_NAMES = tuple(
    name.strip()
    for _, pair in EXPECTED_POSTS.values()
    for name in pair.split("×")
)


class PublishError(Exception):
    """Safe-to-display publishing failure; never includes request credentials."""


def _load_draft_bundle(path: Path) -> list[dict[str, Any]]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise PublishError("Cannot read or parse the comparison draft bundle.") from None

    errors = validate_document(document)
    if errors:
        raise PublishError("Comparison draft validation failed: " + "; ".join(errors))

    posts = document.get("posts")
    if not isinstance(posts, list) or len(posts) != len(EXPECTED_POSTS):
        raise PublishError("The comparison bundle must contain exactly the five reviewed drafts.")

    seen_ids: set[str] = set()
    for post in posts:
        if not isinstance(post, dict):
            raise PublishError("The comparison bundle contains a malformed post.")
        post_id = post.get("post_id")
        if not isinstance(post_id, str) or post_id not in EXPECTED_POSTS or post_id in seen_ids:
            raise PublishError("The comparison bundle contains an unexpected or duplicate post_id.")
        seen_ids.add(post_id)

        expected_tool_id, expected_tool_name = EXPECTED_POSTS[post_id]
        if post.get("tool_id") != expected_tool_id or post.get("tool_name") != expected_tool_name:
            raise PublishError(f"The reviewed tool pair for {post_id} has changed.")
        if post.get("status") != "draft" or post.get("approved_for_publication") is not False:
            raise PublishError(f"{post_id} must remain an unmodified draft in the source bundle.")

        text = post.get("text")
        if not isinstance(text, str) or not text.strip():
            raise PublishError(f"{post_id} has no publishable text.")
        code_points, utf16_units = telegram_lengths(text)
        if code_points > 4096 or utf16_units > 4096:
            raise PublishError(f"{post_id} exceeds Telegram's 4096-character text limit.")
        if re.search(r"\bR8\b", text, flags=re.IGNORECASE):
            raise PublishError(f"{post_id} contains disallowed R8 data.")

        pair_names = tuple(name.strip() for name in expected_tool_name.split("×"))
        if len(pair_names) != 2 or not all(pair_names):
            raise PublishError(f"{post_id} must compare exactly two named tools.")
        for other_name in ALL_TOOL_NAMES:
            if other_name in pair_names:
                continue
            if re.search(rf"(?<!\w){re.escape(other_name)}(?!\w)", text, flags=re.IGNORECASE):
                raise PublishError(f"{post_id} mentions a tool outside its two-tool comparison.")

        official_url = post.get("official_url")
        if not is_https_url(official_url) or official_url not in text:
            raise PublishError(f"{post_id} must include its verified HTTPS official URL.")

    if seen_ids != set(EXPECTED_POSTS):
        raise PublishError("The comparison bundle is missing one or more reviewed drafts.")
    return posts


def select_draft(posts: list[dict[str, Any]], post_id: str) -> dict[str, Any] | None:
    if post_id not in EXPECTED_POSTS:
        return None
    return next((post for post in posts if post.get("post_id") == post_id), None)


def send_telegram(text: str, bot_token: str, channel_id: str, timeout: int = 20) -> int | None:
    if not bot_token or not channel_id:
        raise PublishError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL_ID are required for a live send.")

    # Never log the Telegram URL or the underlying urllib exception: the token is
    # embedded in the endpoint path and may appear in transport error details.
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument("--post-id", required=True, help="One of the five reviewed comparison draft IDs.")
    parser.add_argument("--live", action="store_true", help="Send to Telegram; omitted means a no-network dry run.")
    args = parser.parse_args(argv)

    if args.post_id not in EXPECTED_POSTS:
        print("ERROR: post_id is not one of the five reviewed comparison drafts.", file=sys.stderr)
        return 2

    try:
        posts = _load_draft_bundle(args.bundle)
        post = select_draft(posts, args.post_id)
    except PublishError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if post is None:
        print("ERROR: requested comparison draft was not found.", file=sys.stderr)
        return 1

    if not args.live:
        print(f"DRY RUN: {post['post_id']} ({post['tool_name']}) selected; no Telegram request was made.")
        return 0

    try:
        message_id = send_telegram(
            post["text"],
            os.environ.get("TELEGRAM_BOT_TOKEN", ""),
            os.environ.get("TELEGRAM_CHANNEL_ID", ""),
        )
    except PublishError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    suffix = "" if message_id is None else f" (Telegram message id {message_id})"
    print(f"Published comparison draft {post['post_id']} to the configured Telegram channel{suffix}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
