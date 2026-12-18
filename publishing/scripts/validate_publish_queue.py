#!/usr/bin/env python3
"""Validate Telegram scheduled and upload-batch queue entries without sending anything."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from telegram_media import MAX_CAPTION_CHARS, TelegramMediaError, resolve_photo_asset
from validate_drafts import MAX_TEXT_CHARS, is_https_url, telegram_lengths

DEFAULT_QUEUE = Path(__file__).resolve().parents[1] / "queue" / "telegram_hourly_queue.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
URL_RE = re.compile(r"https?://[^\s<>]+")
MAX_VERIFICATION_AGE_DAYS = 30
MAX_DAILY_POSTS = 10
SLOT_INTERVAL_MINUTES = 12
EXPECTED_TOOL_PAIRS_PER_BATCH = 5
AUTO_PUBLISH_MODE = "auto_within_3h"
TRAILING_URL_PUNCTUATION = ".,!?;:)]}»،؛؟"


def get_publish_mode(post: dict[str, object]) -> str:
    """Keep legacy timestamped items scheduled; untimed new items default to auto-batch mode."""
    explicit_mode = post.get("publish_mode")
    if explicit_mode is not None:
        return explicit_mode if isinstance(explicit_mode, str) else ""
    return "scheduled" if post.get("publish_at") is not None else AUTO_PUBLISH_MODE


def parse_utc_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    if parsed.utcoffset() != timedelta(0):
        return None
    return parsed.astimezone(timezone.utc)


def _valid_date(value: object) -> date | None:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _host(value: str) -> str | None:
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return None
    return host.lower().rstrip(".") if host else None


def _same_official_site(candidate_url: str, official_url: str) -> bool:
    candidate_host = _host(candidate_url)
    official_host = _host(official_url)
    if not candidate_host or not official_host:
        return False
    return candidate_host == official_host or candidate_host.endswith("." + official_host)


def _matches_any_official_site(candidate_url: str, official_urls: list[str]) -> bool:
    return any(_same_official_site(candidate_url, official_url) for official_url in official_urls)


def validate_queue(document: object) -> list[str]:
    errors: list[str] = []
    if not isinstance(document, dict):
        return ["Top-level JSON value must be an object."]

    if document.get("schema_version") != 1:
        errors.append("schema_version must be 1.")
    if document.get("platform") != "telegram":
        errors.append("platform must be 'telegram'.")
    if document.get("timezone") != "UTC":
        errors.append("timezone must be 'UTC'.")

    snapshot = document.get("source_snapshot")
    if not isinstance(snapshot, dict):
        errors.append("source_snapshot must be an object.")
    else:
        digest = snapshot.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            errors.append("source_snapshot.sha256 must be a lowercase SHA-256 digest.")
        if not isinstance(snapshot.get("file_name"), str) or not snapshot["file_name"].strip():
            errors.append("source_snapshot.file_name is required.")
        if _valid_date(snapshot.get("audit_date")) is None:
            errors.append("source_snapshot.audit_date must use YYYY-MM-DD.")

    daily_post_limit = document.get("daily_post_limit", MAX_DAILY_POSTS)
    if (
        isinstance(daily_post_limit, bool)
        or not isinstance(daily_post_limit, int)
        or daily_post_limit != MAX_DAILY_POSTS
    ):
        errors.append(f"daily_post_limit must be {MAX_DAILY_POSTS}.")

    daily_counts: dict[date, int] = {}
    history = document.get("daily_published_history", {})
    if not isinstance(history, dict):
        errors.append("daily_published_history must be an object when provided.")
    else:
        for day_text, record in history.items():
            day = _valid_date(day_text)
            if day is None:
                errors.append(f"daily_published_history key {day_text!r} must be an ISO UTC date.")
                continue
            if not isinstance(record, dict):
                errors.append(f"daily_published_history[{day_text}] must be an object.")
                continue
            count = record.get("count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                errors.append(f"daily_published_history[{day_text}].count must be a non-negative integer.")
                continue
            if not isinstance(record.get("note"), str) or not record["note"].strip():
                errors.append(f"daily_published_history[{day_text}].note is required.")
                continue
            daily_counts[day] = count

    posts = document.get("posts")
    if not isinstance(posts, list):
        return errors + ["posts must be an array."]

    seen_post_ids: set[str] = set()
    tool_groups: dict[tuple[date, int], list[dict[str, object]]] = {}
    educational_auto_tool_ids: dict[date, set[int]] = {}
    seen_slots: set[datetime] = set()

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

        if not isinstance(post.get("tool_name"), str) or not post["tool_name"].strip():
            errors.append(f"{prefix}.tool_name is required.")

        if post.get("status") != "approved":
            errors.append(f"{prefix}.status must be 'approved'; drafts cannot be placed in the publish queue.")
        if post.get("approved_for_publication") is not True:
            errors.append(f"{prefix}.approved_for_publication must be true for a queue entry.")

        verification_date = _valid_date(post.get("verified_at"))
        if verification_date is None:
            errors.append(f"{prefix}.verified_at must use YYYY-MM-DD.")

        publish_mode = get_publish_mode(post)
        if publish_mode not in {"scheduled", AUTO_PUBLISH_MODE}:
            errors.append(f"{prefix}.publish_mode must be 'scheduled' or '{AUTO_PUBLISH_MODE}'.")

        scheduled_at: datetime | None = None
        planned_day: date | None = None
        if publish_mode == AUTO_PUBLISH_MODE:
            if post.get("publish_at") is not None:
                errors.append(f"{prefix}.publish_at must be omitted for {AUTO_PUBLISH_MODE} posts.")
            planned_day = _valid_date(post.get("batch_date"))
            if planned_day is None:
                errors.append(f"{prefix}.batch_date must use YYYY-MM-DD for {AUTO_PUBLISH_MODE} posts.")
            delivery_state = post.get("delivery_state")
            if delivery_state is not None and (
                not isinstance(delivery_state, str)
                or delivery_state not in {"confirmed_published", "held_for_next_utc_day"}
            ):
                errors.append(f"{prefix}.delivery_state is not recognized for an auto-publish post.")
        else:
            scheduled_at = parse_utc_datetime(post.get("publish_at"))
            if scheduled_at is None:
                errors.append(f"{prefix}.publish_at must be a UTC ISO timestamp ending in Z.")
            else:
                planned_day = scheduled_at.date()
                if scheduled_at.minute % SLOT_INTERVAL_MINUTES != 0 or scheduled_at.second != 0 or scheduled_at.microsecond != 0:
                    errors.append(
                        f"{prefix}.publish_at must be on a UTC {SLOT_INTERVAL_MINUTES}-minute boundary "
                        "(minute 00, 12, 24, 36, or 48)."
                    )
                if scheduled_at in seen_slots:
                    errors.append(
                        f"{prefix}.publish_at duplicates an existing UTC {SLOT_INTERVAL_MINUTES}-minute slot: "
                        f"{post.get('publish_at')}."
                    )
                seen_slots.add(scheduled_at)
                if verification_date is not None:
                    days_old = (scheduled_at.date() - verification_date).days
                    if days_old < 0:
                        errors.append(f"{prefix}.verified_at cannot be later than publish_at.")
                    elif days_old > MAX_VERIFICATION_AGE_DAYS:
                        errors.append(
                            f"{prefix}.verified_at is more than {MAX_VERIFICATION_AGE_DAYS} days before publish_at; re-verify first."
                        )
        if planned_day is not None:
            daily_counts[planned_day] = daily_counts.get(planned_day, 0) + 1
            if isinstance(tool_id, int) and not isinstance(tool_id, bool):
                tool_groups.setdefault((planned_day, tool_id), []).append(post)
                if publish_mode == AUTO_PUBLISH_MODE and "post_type" in post:
                    educational_auto_tool_ids.setdefault(planned_day, set()).add(tool_id)

        approval = post.get("approval")
        if not isinstance(approval, dict):
            errors.append(f"{prefix}.approval must be an object with reviewer, time, and reference.")
        else:
            if not isinstance(approval.get("approved_by"), str) or not approval["approved_by"].strip():
                errors.append(f"{prefix}.approval.approved_by is required.")
            approved_at = parse_utc_datetime(approval.get("approved_at"))
            if approved_at is None:
                errors.append(f"{prefix}.approval.approved_at must be a UTC ISO timestamp ending in Z.")
            elif scheduled_at is not None and approved_at > scheduled_at:
                errors.append(f"{prefix}.approval.approved_at cannot be later than publish_at.")
            if not isinstance(approval.get("approval_ref"), str) or not approval["approval_ref"].strip():
                errors.append(f"{prefix}.approval.approval_ref is required.")

        if not isinstance(post.get("research_ref"), str) or not post["research_ref"].strip():
            errors.append(f"{prefix}.research_ref is required.")

        official_url = post.get("official_url")
        if not is_https_url(official_url):
            errors.append(f"{prefix}.official_url must be a valid HTTPS URL.")

        official_urls_value = post.get("official_urls", [official_url])
        official_urls: list[str] = []
        if not isinstance(official_urls_value, list) or not official_urls_value:
            errors.append(f"{prefix}.official_urls must be a non-empty array of official HTTPS URLs when provided.")
        else:
            for official_index, candidate in enumerate(official_urls_value, start=1):
                if not is_https_url(candidate):
                    errors.append(f"{prefix}.official_urls[{official_index}] must be a valid HTTPS URL.")
                else:
                    official_urls.append(candidate)
            if isinstance(official_url, str) and is_https_url(official_url) and not any(
                _same_official_site(official_url, candidate) for candidate in official_urls
            ):
                errors.append(f"{prefix}.official_urls must include the official_url domain.")

        source_urls = post.get("source_urls")
        if not isinstance(source_urls, list) or not source_urls:
            errors.append(f"{prefix}.source_urls must be a non-empty array of official HTTPS sources.")
        else:
            for source_index, source_url in enumerate(source_urls, start=1):
                if not is_https_url(source_url):
                    errors.append(f"{prefix}.source_urls[{source_index}] must be a valid HTTPS URL.")
                elif official_urls and not _matches_any_official_site(source_url, official_urls):
                    errors.append(f"{prefix}.source_urls[{source_index}] must use an official site domain listed in official_urls.")

        photo_path = post.get("photo_path")
        has_photo = photo_path is not None
        text = post.get("text")
        delivery_text: str | None = None
        field_name = "photo_caption" if has_photo else "text"

        if has_photo:
            if "text" in post:
                errors.append(f"{prefix}.text must be omitted for photo posts; use photo_caption instead.")
            caption = post.get("photo_caption")
            if not isinstance(caption, str) or not caption.strip():
                errors.append(f"{prefix}.photo_caption must be a non-empty string when photo_path is set.")
            else:
                delivery_text = caption
                code_points, utf16_units = telegram_lengths(caption)
                if code_points > MAX_CAPTION_CHARS or utf16_units > MAX_CAPTION_CHARS:
                    errors.append(
                        f"{prefix}.photo_caption exceeds {MAX_CAPTION_CHARS} characters "
                        f"(Unicode code points={code_points}, UTF-16 units={utf16_units})."
                    )

            photo_sha256 = post.get("photo_sha256")
            if not isinstance(photo_sha256, str) or not SHA256_RE.fullmatch(photo_sha256):
                errors.append(f"{prefix}.photo_sha256 must be a lowercase SHA-256 digest for photo posts.")
            try:
                resolve_photo_asset(photo_path, photo_sha256)
            except TelegramMediaError as exc:
                errors.append(f"{prefix}.photo_path is invalid: {exc}")

            visual_type = post.get("visual_type")
            valid_visual_type = isinstance(visual_type, str) and visual_type in {
                "illustration",
                "diagram",
                "screenshot",
                "photo",
            }
            if not valid_visual_type:
                errors.append(f"{prefix}.visual_type must identify the photo as illustration, diagram, screenshot, or photo.")
            image_description = post.get("image_description")
            if not isinstance(image_description, str) or not image_description.strip():
                errors.append(f"{prefix}.image_description must honestly describe the attached photo.")
            elif isinstance(caption, str):
                transparency_labels = {
                    "illustration": ("رسم توضيحي", "رسمة توضيحية"),
                    "diagram": ("مخطط", "رسم تخطيطي"),
                    "screenshot": ("لقطة شاشة", "صورة شاشة"),
                    "photo": ("صورة فوتوغرافية", "صورة حقيقية"),
                }
                labels = transparency_labels.get(visual_type, ()) if isinstance(visual_type, str) else ()
                if labels and not any(label in caption for label in labels):
                    errors.append(f"{prefix}.photo_caption must truthfully label its {visual_type} image.")
        else:
            if not isinstance(text, str) or not text.strip():
                errors.append(f"{prefix}.text must be a non-empty string.")
            else:
                delivery_text = text
                code_points, utf16_units = telegram_lengths(text)
                if code_points > MAX_TEXT_CHARS or utf16_units > MAX_TEXT_CHARS:
                    errors.append(
                        f"{prefix}.text exceeds {MAX_TEXT_CHARS} characters "
                        f"(Unicode code points={code_points}, UTF-16 units={utf16_units})."
                    )
            if post.get("photo_caption") is not None:
                errors.append(f"{prefix}.photo_caption cannot be set without photo_path.")
            if post.get("photo_sha256") is not None:
                errors.append(f"{prefix}.photo_sha256 cannot be set without photo_path.")
            if post.get("image_description") is not None or post.get("visual_type") is not None:
                errors.append(f"{prefix}.image_description and visual_type require photo_path.")

        if isinstance(delivery_text, str):
            if isinstance(official_url, str) and is_https_url(official_url) and official_url not in delivery_text:
                errors.append(f"{prefix}.{field_name} must include its official_url.")
            for raw_url in URL_RE.findall(delivery_text):
                text_url = raw_url.rstrip(TRAILING_URL_PUNCTUATION)
                if not is_https_url(text_url):
                    errors.append(f"{prefix}.{field_name} may contain only HTTPS links.")
                elif official_urls and not _matches_any_official_site(text_url, official_urls):
                    errors.append(f"{prefix}.{field_name} contains a non-official link: {text_url}.")

    for (day, tool_id), tool_posts in tool_groups.items():
        if len(tool_posts) == 1:
            if "post_type" in tool_posts[0]:
                post_type = tool_posts[0].get("post_type")
                if post_type != "guide" and post_type != "practice":
                    errors.append(
                        f"Tool {tool_id} on {day.isoformat()} has an invalid post_type; use 'guide' or 'practice'."
                    )
                else:
                    errors.append(
                        f"Tool {tool_id} on {day.isoformat()} has a lone {post_type} post; its guide/practice pair is incomplete."
                    )
            continue
        if len(tool_posts) > 2:
            errors.append(
                f"Tool {tool_id} on {day.isoformat()} has {len(tool_posts)} posts; at most one guide/practice pair is allowed."
            )
            continue

        post_types = [post.get("post_type") for post in tool_posts]
        if post_types.count("guide") != 1 or post_types.count("practice") != 1:
            errors.append(
                f"Tool {tool_id} on {day.isoformat()} must have exactly one 'guide' and one 'practice' post."
            )
        if any(post.get("tool_name") != tool_posts[0].get("tool_name") for post in tool_posts[1:]):
            errors.append(f"Tool {tool_id} on {day.isoformat()} must use one consistent tool_name across its pair.")
        publish_modes = [get_publish_mode(post) for post in tool_posts]
        if any(mode != publish_modes[0] for mode in publish_modes[1:]):
            errors.append(f"Tool {tool_id} on {day.isoformat()} must use one publish_mode across its pair.")

    for day, tool_ids in sorted(educational_auto_tool_ids.items()):
        if len(tool_ids) != EXPECTED_TOOL_PAIRS_PER_BATCH:
            errors.append(
                f"Educational auto-publish batch on {day.isoformat()} must contain exactly "
                f"{EXPECTED_TOOL_PAIRS_PER_BATCH} tool pairs ({EXPECTED_TOOL_PAIRS_PER_BATCH * 2} posts)."
            )

    for day, count in sorted(daily_counts.items()):
        if count > MAX_DAILY_POSTS:
            errors.append(
                f"UTC date {day.isoformat()} has {count} queued or historical post(s), above the daily limit of {MAX_DAILY_POSTS}."
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("queue", nargs="?", type=Path, default=DEFAULT_QUEUE)
    args = parser.parse_args(argv)

    try:
        document = json.loads(args.queue.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot read queue {args.queue}: {exc}", file=sys.stderr)
        return 2

    errors = validate_queue(document)
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1

    posts = document["posts"]
    print(f"Validated Telegram queue ({len(posts)} approved post(s)); no publication was performed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
