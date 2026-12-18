#!/usr/bin/env python3
"""Validate Telegram draft bundles; this program never publishes messages."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from telegram_media import MAX_CAPTION_CHARS, TelegramMediaError, resolve_photo_asset, telegram_lengths

MAX_TEXT_CHARS = 4096
LEGACY_EXPECTED_TOOL_IDS = {199, 709, 1263, 1567, 2390, 1880, 1583, 1723, 1502, 2180}
R8_EXPECTED_TOOL_IDS = {12, 14, 55, 62, 144, 155, 186, 317, 323, 328}
REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PUBLISHING_DIR = Path(__file__).resolve().parents[1]
DEFAULT_BUNDLE = PUBLISHING_DIR / "drafts" / "telegram_tools_2026-12-12.json"
PHOTO_TOOLS_BUNDLE = PUBLISHING_DIR / "drafts" / "telegram_photo_tools_2026-12-14.json"
NEXT_EDUCATIONAL_BATCH_BUNDLE = PUBLISHING_DIR / "drafts" / "telegram_tools_next_batch_2026-12-12.json"
DEFAULT_BUNDLES = (DEFAULT_BUNDLE, PHOTO_TOOLS_BUNDLE, NEXT_EDUCATIONAL_BATCH_BUNDLE)
EXPECTED_EDUCATIONAL_BATCH_TOOL_COUNT = 5
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_https_url(value: object) -> bool:
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return False
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


def _is_existing_reference(value: object, allowed_directory: Path) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    reference = Path(value)
    if reference.is_absolute() or ".." in reference.parts:
        return False
    allowed_root = (REPOSITORY_ROOT / allowed_directory).resolve()
    target = (REPOSITORY_ROOT / reference).resolve()
    try:
        target.relative_to(allowed_root)
    except ValueError:
        return False
    return target.is_file()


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
        if not isinstance(snapshot.get("file_name"), str) or not snapshot["file_name"].strip():
            errors.append("source_snapshot.file_name is required.")
        audit_date = snapshot.get("audit_date")
        if not isinstance(audit_date, str) or not DATE_RE.fullmatch(audit_date):
            errors.append("source_snapshot.audit_date must use YYYY-MM-DD.")
        else:
            try:
                date.fromisoformat(audit_date)
            except ValueError:
                errors.append("source_snapshot.audit_date must be a real calendar date.")

    declared_ids = document.get("expected_tool_ids")
    if declared_ids is None:
        expected_tool_ids = LEGACY_EXPECTED_TOOL_IDS
    elif (
        not isinstance(declared_ids, list)
        or not declared_ids
        or any(isinstance(tool_id, bool) or not isinstance(tool_id, int) for tool_id in declared_ids)
        or len(set(declared_ids)) != len(declared_ids)
    ):
        errors.append("expected_tool_ids must be a non-empty array of unique integers.")
        expected_tool_ids = set()
    else:
        expected_tool_ids = set(declared_ids)

    posts = document.get("posts")
    if not isinstance(posts, list) or not posts:
        return errors + ["posts must be a non-empty array."]

    seen_post_ids: set[str] = set()
    actual_tool_ids: set[int] = set()
    posts_by_tool_id: dict[int, list[dict[str, object]]] = {}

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
            posts_by_tool_id.setdefault(tool_id, []).append(post)

        if not isinstance(post.get("tool_name"), str) or not post["tool_name"].strip():
            errors.append(f"{prefix}.tool_name is required.")
        if post.get("status") != "draft":
            errors.append(f"{prefix}.status must remain 'draft'; this repository does not publish.")
        if post.get("approved_for_publication") is not False:
            errors.append(f"{prefix}.approved_for_publication must be false in this draft bundle.")

        verified_at = post.get("verified_at")
        if verified_at is not None:
            if not isinstance(verified_at, str) or not DATE_RE.fullmatch(verified_at):
                errors.append(f"{prefix}.verified_at must use YYYY-MM-DD when provided.")
            else:
                try:
                    date.fromisoformat(verified_at)
                except ValueError:
                    errors.append(f"{prefix}.verified_at must be a real calendar date.")
                audit_date = snapshot.get("audit_date") if isinstance(snapshot, dict) else None
                if verified_at != audit_date:
                    errors.append(f"{prefix}.verified_at must match source_snapshot.audit_date.")

        photo_path = post.get("photo_path")
        has_photo = photo_path is not None
        text = post.get("text")
        caption = post.get("photo_caption")
        delivery_text: str | None = None

        if has_photo:
            if "text" in post:
                errors.append(f"{prefix}.text must be omitted for photo posts; use photo_caption instead.")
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

            expected_hash = post.get("photo_sha256")
            if not isinstance(expected_hash, str) or not SHA256_RE.fullmatch(expected_hash):
                errors.append(f"{prefix}.photo_sha256 must be a lowercase SHA-256 digest for photo posts.")
            try:
                resolve_photo_asset(photo_path, expected_hash)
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
            if post.get("photo_sha256") is not None:
                errors.append(f"{prefix}.photo_sha256 cannot be set without photo_path.")

        official_url = post.get("official_url")
        if not is_https_url(official_url):
            errors.append(f"{prefix}.official_url must be a valid HTTPS URL.")
        elif isinstance(delivery_text, str) and official_url not in delivery_text:
            field_name = "photo_caption" if has_photo else "text"
            errors.append(f"{prefix}.{field_name} must include its official_url.")

        source_urls = post.get("source_urls")
        if not isinstance(source_urls, list) or not source_urls:
            errors.append(f"{prefix}.source_urls must be a non-empty array.")
        else:
            for url_index, url in enumerate(source_urls, start=1):
                if not is_https_url(url):
                    errors.append(f"{prefix}.source_urls[{url_index}] must be a valid HTTPS URL.")

        if has_photo or (isinstance(tool_id, int) and not isinstance(tool_id, bool) and tool_id in R8_EXPECTED_TOOL_IDS):
            if not _is_existing_reference(post.get("research_ref"), Path("publishing/research")):
                errors.append(f"{prefix}.research_ref must point to an existing file under publishing/research/.")
        if isinstance(tool_id, int) and not isinstance(tool_id, bool) and tool_id in R8_EXPECTED_TOOL_IDS:
            if not _is_existing_reference(
                post.get("comparison_ref"), Path("publishing/research/comparisons")
            ):
                errors.append(
                    f"{prefix}.comparison_ref must point to an existing file under publishing/research/comparisons/."
                )

        review_notes = post.get("review_notes")
        if not isinstance(review_notes, list) or not all(isinstance(note, str) for note in review_notes):
            errors.append(f"{prefix}.review_notes must be an array of strings.")

    educational_pair_mode = any(
        isinstance(post, dict) and "post_type" in post
        for post in posts
    )
    if educational_pair_mode:
        if len(actual_tool_ids) != EXPECTED_EDUCATIONAL_BATCH_TOOL_COUNT:
            errors.append(
                f"educational draft batch must contain exactly {EXPECTED_EDUCATIONAL_BATCH_TOOL_COUNT} distinct tools."
            )
        for tool_id, tool_posts in posts_by_tool_id.items():
            post_types = [post.get("post_type") for post in tool_posts]
            if len(tool_posts) != 2 or post_types.count("guide") != 1 or post_types.count("practice") != 1:
                errors.append(f"tool_id {tool_id} must have exactly one guide and one practice draft.")
    else:
        for tool_id, tool_posts in posts_by_tool_id.items():
            if len(tool_posts) > 1:
                errors.append(f"post bundle has duplicate tool_id {tool_id}; add guide/practice post_type roles for pairs.")

    if actual_tool_ids != expected_tool_ids:
        missing = sorted(expected_tool_ids - actual_tool_ids)
        unexpected = sorted(actual_tool_ids - expected_tool_ids)
        errors.append(f"tool_id set mismatch; missing={missing}, unexpected={unexpected}.")

    return errors


def _print_post_summary(post: dict[str, object]) -> None:
    photo_path = post.get("photo_path")
    if photo_path is not None:
        caption = post.get("photo_caption")
        assert isinstance(caption, str)
        points, utf16_units = telegram_lengths(caption)
        asset = resolve_photo_asset(photo_path, post.get("photo_sha256"))
        print(
            f"- {post['tool_id']} {post['tool_name']}: photo caption={points}/{MAX_CAPTION_CHARS} chars, "
            f"{utf16_units} UTF-16 units; {asset.width}x{asset.height} {asset.mime_type}, {asset.size} bytes"
        )
        return

    text = post["text"]
    assert isinstance(text, str)
    points, utf16_units = telegram_lengths(text)
    caption = post.get("photo_caption")
    caption_info = "no photo caption" if caption is None else f"caption={telegram_lengths(str(caption))[0]}/{MAX_CAPTION_CHARS} chars"
    print(f"- {post['tool_id']} {post['tool_name']}: {points}/{MAX_TEXT_CHARS} chars, {utf16_units} UTF-16 units; {caption_info}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "bundles",
        nargs="*",
        type=Path,
        help="Draft JSON bundle(s). Defaults to the programming, AI-tools photo, and next educational batch bundles.",
    )
    args = parser.parse_args(argv)
    bundles = args.bundles or list(DEFAULT_BUNDLES)

    failed = False
    for bundle in bundles:
        try:
            document = json.loads(bundle.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"ERROR: cannot read {bundle}: {exc}", file=sys.stderr)
            failed = True
            continue

        errors = validate_document(document)
        if errors:
            failed = True
            for error in errors:
                print(f"ERROR: {bundle}: {error}", file=sys.stderr)
            continue

        posts = document["posts"]
        print(f"Validated {len(posts)} draft(s) in {bundle}; no publication was performed.")
        for post in posts:
            _print_post_summary(post)

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
