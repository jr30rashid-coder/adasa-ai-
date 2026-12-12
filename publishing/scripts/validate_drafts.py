#!/usr/bin/env python3
"""Validate the reviewed-draft bundle; this program never publishes messages."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

MAX_TEXT_CHARS = 4096
MAX_CAPTION_CHARS = 1024
EXPECTED_TOOL_IDS = {199, 709, 1263, 1567, 2390, 1880, 1583, 1723, 1502, 2180}
DEFAULT_BUNDLE = Path(__file__).resolve().parents[1] / "drafts" / "telegram_tools_2026-12-12.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def telegram_lengths(text: str) -> tuple[int, int]:
    """Return Unicode code points and UTF-16 code units, never UTF-8 bytes."""
    return len(text), len(text.encode("utf-16-le")) // 2


def is_https_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.netloc)


def validate_document(document: object) -> list[str]:
    errors: list[str] = []
    if not isinstance(document, dict):
        return ["Top-level JSON value must be an object."]

    if document.get("schema_version") != 1:
        errors.append("schema_version must be 1.")
    if document.get("platform") != "telegram":
        errors.append("platform must be 'telegram'.")
    if document.get("language") != "ar":
        errors.append("language must be 'ar'.")

    snapshot = document.get("source_snapshot")
    if not isinstance(snapshot, dict):
        errors.append("source_snapshot must be an object.")
    else:
        digest = snapshot.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            errors.append("source_snapshot.sha256 must be a lowercase SHA-256 digest.")
        if not snapshot.get("file_name"):
            errors.append("source_snapshot.file_name is required.")
        if not snapshot.get("audit_date"):
            errors.append("source_snapshot.audit_date is required.")

    posts = document.get("posts")
    if not isinstance(posts, list) or not posts:
        return errors + ["posts must be a non-empty array."]

    seen_post_ids: set[str] = set()
    seen_tool_ids: set[int] = set()
    actual_tool_ids: set[int] = set()

    for index, post in enumerate(posts, start=1):
        prefix = f"posts[{index}]"
        if not isinstance(post, dict):
            errors.append(f"{prefix} must be an object.")
            continue

        post_id = post.get("post_id")
        if not isinstance(post_id, str) or not post_id.strip():
            errors.append(f"{prefix}.post_id is required.")
        elif post_id in seen_post_ids:
            errors.append(f"{prefix}.post_id is duplicated: {post_id}.")
        else:
            seen_post_ids.add(post_id)

        tool_id = post.get("tool_id")
        if isinstance(tool_id, bool) or not isinstance(tool_id, int):
            errors.append(f"{prefix}.tool_id must be an integer.")
        else:
            actual_tool_ids.add(tool_id)
            if tool_id in seen_tool_ids:
                errors.append(f"{prefix}.tool_id is duplicated: {tool_id}.")
            seen_tool_ids.add(tool_id)

        if not isinstance(post.get("tool_name"), str) or not post["tool_name"].strip():
            errors.append(f"{prefix}.tool_name is required.")
        if post.get("status") != "draft":
            errors.append(f"{prefix}.status must remain 'draft'; this repository does not publish.")
        if post.get("approved_for_publication") is not False:
            errors.append(f"{prefix}.approved_for_publication must be false in this draft bundle.")

        text = post.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(f"{prefix}.text must be a non-empty string.")
        else:
            code_points, utf16_units = telegram_lengths(text)
            if code_points > MAX_TEXT_CHARS or utf16_units > MAX_TEXT_CHARS:
                errors.append(
                    f"{prefix}.text exceeds {MAX_TEXT_CHARS} characters "
                    f"(Unicode code points={code_points}, UTF-16 units={utf16_units})."
                )

        caption = post.get("photo_caption")
        if caption is not None:
            if not isinstance(caption, str):
                errors.append(f"{prefix}.photo_caption must be a string or null.")
            else:
                code_points, utf16_units = telegram_lengths(caption)
                if code_points > MAX_CAPTION_CHARS or utf16_units > MAX_CAPTION_CHARS:
                    errors.append(
                        f"{prefix}.photo_caption exceeds {MAX_CAPTION_CHARS} characters "
                        f"(Unicode code points={code_points}, UTF-16 units={utf16_units})."
                    )

        if not is_https_url(post.get("official_url")):
            errors.append(f"{prefix}.official_url must be a valid HTTPS URL.")

        source_urls = post.get("source_urls")
        if not isinstance(source_urls, list) or not source_urls:
            errors.append(f"{prefix}.source_urls must be a non-empty array.")
        else:
            for url_index, url in enumerate(source_urls, start=1):
                if not is_https_url(url):
                    errors.append(f"{prefix}.source_urls[{url_index}] must be a valid HTTPS URL.")

        review_notes = post.get("review_notes")
        if not isinstance(review_notes, list) or not all(isinstance(note, str) for note in review_notes):
            errors.append(f"{prefix}.review_notes must be an array of strings.")

    if actual_tool_ids != EXPECTED_TOOL_IDS:
        missing = sorted(EXPECTED_TOOL_IDS - actual_tool_ids)
        unexpected = sorted(actual_tool_ids - EXPECTED_TOOL_IDS)
        errors.append(f"tool_id set mismatch; missing={missing}, unexpected={unexpected}.")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", nargs="?", type=Path, default=DEFAULT_BUNDLE)
    args = parser.parse_args(argv)

    try:
        document = json.loads(args.bundle.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot read {args.bundle}: {exc}", file=sys.stderr)
        return 2

    errors = validate_document(document)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    posts = document["posts"]
    print(f"Validated {len(posts)} Telegram draft(s); no publication was performed.")
    for post in posts:
        points, utf16_units = telegram_lengths(post["text"])
        caption = post.get("photo_caption")
        caption_info = "no photo caption" if caption is None else f"caption={telegram_lengths(caption)[0]}/1024 chars"
        print(f"- {post['tool_id']} {post['tool_name']}: {points}/4096 chars, {utf16_units} UTF-16 units; {caption_info}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
