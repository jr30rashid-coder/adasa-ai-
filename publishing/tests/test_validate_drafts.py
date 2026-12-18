from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from validate_drafts import (  # noqa: E402
    DEFAULT_BUNDLE,
    DEFAULT_BUNDLES,
    NEXT_EDUCATIONAL_BATCH_BUNDLE,
    PHOTO_TOOLS_BUNDLE,
    telegram_lengths,
    validate_document,
)


def r8_draft_document() -> dict[str, object]:
    """Build a minimal R8-shaped fixture to exercise scoped research references."""
    programming = json.loads(DEFAULT_BUNDLE.read_text(encoding="utf-8"))
    post = copy.deepcopy(programming["posts"][0])
    for photo_field in ("photo_path", "photo_sha256", "photo_caption", "visual_type", "image_description"):
        post.pop(photo_field, None)
    post.update(
        {
            "post_id": "telegram-tool-12-autogpt",
            "tool_id": 12,
            "tool_name": "AutoGPT",
            "verified_at": "2026-12-12",
            "research_ref": "publishing/research/auto-gpt-tool-12-2026-12-12.md",
            "comparison_ref": "publishing/research/comparisons/tool-12-autogpt-alternatives-2026-12-12.md",
            "official_url": "https://agpt.co/",
            "source_urls": ["https://agpt.co/"],
            "text": "تعريف توضيحي عن AutoGPT. https://agpt.co/",
            "review_notes": [],
        }
    )
    programming["expected_tool_ids"] = [12]
    programming["posts"] = [post]
    return programming


class DraftValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.document = json.loads(DEFAULT_BUNDLE.read_text(encoding="utf-8"))

    def test_current_programming_bundle_is_valid(self) -> None:
        self.assertEqual(validate_document(self.document), [])

    def test_all_default_bundles_are_valid(self) -> None:
        for bundle in DEFAULT_BUNDLES:
            with self.subTest(bundle=bundle.name):
                document = json.loads(bundle.read_text(encoding="utf-8"))
                self.assertEqual(validate_document(document), [])

    def test_ai_tools_photo_bundle_has_ten_unapproved_photo_drafts(self) -> None:
        document = json.loads(PHOTO_TOOLS_BUNDLE.read_text(encoding="utf-8"))
        self.assertEqual(len(document["posts"]), 10)
        self.assertTrue(all(post["approved_for_publication"] is False for post in document["posts"]))
        self.assertTrue(all(post["visual_type"] == "illustration" for post in document["posts"]))
        self.assertTrue(all(post.get("photo_path") and post.get("photo_caption") for post in document["posts"]))
        self.assertEqual(validate_document(document), [])

    def test_next_educational_batch_has_five_unapproved_guide_practice_pairs(self) -> None:
        document = json.loads(NEXT_EDUCATIONAL_BATCH_BUNDLE.read_text(encoding="utf-8"))
        self.assertEqual(len(document["posts"]), 10)
        self.assertEqual(len({post["tool_id"] for post in document["posts"]}), 5)
        self.assertTrue(all(post["status"] == "draft" for post in document["posts"]))
        self.assertTrue(all(post["approved_for_publication"] is False for post in document["posts"]))
        for index in range(0, 10, 2):
            guide, practice = document["posts"][index : index + 2]
            self.assertEqual(guide["tool_id"], practice["tool_id"])
            self.assertEqual([guide["post_type"], practice["post_type"]], ["guide", "practice"])
        self.assertEqual(validate_document(document), [])

    def test_educational_draft_pair_rejects_duplicate_roles(self) -> None:
        document = json.loads(NEXT_EDUCATIONAL_BATCH_BUNDLE.read_text(encoding="utf-8"))
        document["posts"][1]["post_type"] = "guide"
        errors = validate_document(document)
        self.assertTrue(any("exactly one guide and one practice draft" in error for error in errors))

    def test_educational_draft_requires_five_distinct_tools(self) -> None:
        document = json.loads(NEXT_EDUCATIONAL_BATCH_BUNDLE.read_text(encoding="utf-8"))
        document["posts"] = [post for post in document["posts"] if post["tool_id"] != 64]
        errors = validate_document(document)
        self.assertTrue(any("exactly 5 distinct tools" in error for error in errors))

    def test_photo_draft_requires_image_caption_and_truthful_visual_label(self) -> None:
        document = json.loads(PHOTO_TOOLS_BUNDLE.read_text(encoding="utf-8"))
        post = document["posts"][0]
        post["photo_caption"] = "شرح بلا رابط أو بيان عن الرسم."
        errors = validate_document(document)
        self.assertTrue(any("truthfully label its illustration image" in error for error in errors))
        self.assertTrue(any("must include its official_url" in error for error in errors))

    def test_photo_draft_rejects_path_traversal_or_hash_mismatch(self) -> None:
        document = json.loads(PHOTO_TOOLS_BUNDLE.read_text(encoding="utf-8"))
        document["posts"][0]["photo_path"] = "publishing/assets/../../README.md"
        document["posts"][1]["photo_sha256"] = "0" * 64
        errors = validate_document(document)
        self.assertTrue(any("photo_path is invalid" in error and "relative path" in error for error in errors))
        self.assertTrue(any("SHA-256 does not match" in error for error in errors))

    def test_photo_caption_limit_is_checked_on_photo_only_bundle(self) -> None:
        document = json.loads(PHOTO_TOOLS_BUNDLE.read_text(encoding="utf-8"))
        document["posts"][0]["photo_caption"] = "ا" * 1025
        errors = validate_document(document)
        self.assertTrue(any("photo_caption exceeds 1024" in error for error in errors))

    def test_message_over_4096_characters_is_rejected(self) -> None:
        document = r8_draft_document()
        document["posts"][0]["text"] = "ا" * 4097
        errors = validate_document(document)
        self.assertTrue(any("text exceeds 4096" in error for error in errors))

    def test_photo_caption_over_1024_characters_is_rejected(self) -> None:
        document = copy.deepcopy(self.document)
        document["posts"][0]["photo_caption"] = "ا" * 1025
        errors = validate_document(document)
        self.assertTrue(any("photo_caption exceeds 1024" in error for error in errors))

    def test_approval_cannot_be_marked_true_in_draft_bundle(self) -> None:
        document = copy.deepcopy(self.document)
        document["posts"][0]["approved_for_publication"] = True
        errors = validate_document(document)
        self.assertTrue(any("approved_for_publication must be false" in error for error in errors))

    def test_declared_tool_ids_must_match_bundle_contents(self) -> None:
        document = copy.deepcopy(self.document)
        document["expected_tool_ids"] = [12, 14]
        errors = validate_document(document)
        self.assertTrue(any("tool_id set mismatch" in error for error in errors))

    def test_r8_research_references_must_exist_in_scoped_directories(self) -> None:
        document = r8_draft_document()
        self.assertEqual(validate_document(document), [])
        post = document["posts"][0]
        post["research_ref"] = "../../../README.md"
        post["comparison_ref"] = "publishing/research/comparisons/missing.md"
        errors = validate_document(document)
        self.assertTrue(any("research_ref must point to an existing file" in error for error in errors))
        self.assertTrue(any("comparison_ref must point to an existing file" in error for error in errors))

    def test_non_integer_tool_id_does_not_crash_r8_reference_validation(self) -> None:
        document = r8_draft_document()
        document["posts"][0]["tool_id"] = []
        errors = validate_document(document)
        self.assertTrue(any("tool_id must be an integer" in error for error in errors))

    def test_verified_date_must_be_iso_date_when_present(self) -> None:
        document = r8_draft_document()
        document["posts"][0]["verified_at"] = "12-12-2026"
        errors = validate_document(document)
        self.assertTrue(any("verified_at must use YYYY-MM-DD" in error for error in errors))

    def test_official_url_must_be_present_in_message(self) -> None:
        document = r8_draft_document()
        document["posts"][0]["text"] = "تعريف عن AutoGPT بلا رابط."
        errors = validate_document(document)
        self.assertTrue(any("text must include its official_url" in error for error in errors))

    def test_counts_unicode_code_points_and_utf16_units_not_utf8_bytes(self) -> None:
        self.assertEqual(telegram_lengths("أ"), (1, 1))
        self.assertEqual(telegram_lengths("🙂"), (1, 2))


if __name__ == "__main__":
    unittest.main()
