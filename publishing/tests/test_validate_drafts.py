from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from validate_drafts import (  # noqa: E402
    AUTOGPT_DRAFT,
    DEFAULT_BUNDLE,
    DEFAULT_BUNDLES,
    R8_DRAFTS,
    REPOSITORY_ROOT,
    telegram_lengths,
    validate_document,
)


class DraftValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.document = json.loads(DEFAULT_BUNDLE.read_text(encoding="utf-8"))
        cls.autogpt_document = json.loads(AUTOGPT_DRAFT.read_text(encoding="utf-8"))

    def test_current_programming_bundle_is_valid(self) -> None:
        self.assertEqual(validate_document(self.document), [])

    def test_autogpt_research_draft_is_valid(self) -> None:
        self.assertEqual(validate_document(self.autogpt_document), [])

    def test_all_default_bundles_are_valid(self) -> None:
        for bundle in DEFAULT_BUNDLES:
            with self.subTest(bundle=bundle.name):
                document = json.loads(bundle.read_text(encoding="utf-8"))
                self.assertEqual(validate_document(document), [])

    def test_each_r8_tool_has_research_and_five_alternative_files(self) -> None:
        self.assertEqual(len(R8_DRAFTS), 10)
        for bundle in R8_DRAFTS:
            with self.subTest(bundle=bundle.name):
                document = json.loads(bundle.read_text(encoding="utf-8"))
                post = document["posts"][0]
                research = (REPOSITORY_ROOT / post["research_ref"]).resolve()
                comparison = (REPOSITORY_ROOT / post["comparison_ref"]).resolve()
                self.assertTrue(research.is_file())
                self.assertTrue(comparison.is_file())
                table_rows = [
                    line for line in comparison.read_text(encoding="utf-8").splitlines() if line.startswith("| **")
                ]
                self.assertEqual(len(table_rows), 5)

    def test_message_over_4096_characters_is_rejected(self) -> None:
        document = copy.deepcopy(self.document)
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
        document = copy.deepcopy(self.autogpt_document)
        document["expected_tool_ids"] = [12, 14]
        errors = validate_document(document)
        self.assertTrue(any("tool_id set mismatch" in error for error in errors))

    def test_r8_research_references_must_exist_in_scoped_directories(self) -> None:
        document = copy.deepcopy(self.autogpt_document)
        post = document["posts"][0]
        post["research_ref"] = "../../../README.md"
        post["comparison_ref"] = "publishing/research/comparisons/missing.md"
        errors = validate_document(document)
        self.assertTrue(any("research_ref must point to an existing file" in error for error in errors))
        self.assertTrue(any("comparison_ref must point to an existing file" in error for error in errors))

    def test_non_integer_tool_id_does_not_crash_r8_reference_validation(self) -> None:
        document = copy.deepcopy(self.autogpt_document)
        document["posts"][0]["tool_id"] = []
        errors = validate_document(document)
        self.assertTrue(any("tool_id must be an integer" in error for error in errors))

    def test_verified_date_must_be_iso_date_when_present(self) -> None:
        document = copy.deepcopy(self.autogpt_document)
        document["posts"][0]["verified_at"] = "12-12-2026"
        errors = validate_document(document)
        self.assertTrue(any("verified_at must use YYYY-MM-DD" in error for error in errors))

    def test_official_url_must_be_present_in_message(self) -> None:
        document = copy.deepcopy(self.autogpt_document)
        document["posts"][0]["text"] = document["posts"][0]["text"].replace("https://agpt.co/", "")
        errors = validate_document(document)
        self.assertTrue(any("text must include its official_url" in error for error in errors))

    def test_counts_unicode_code_points_and_utf16_units_not_utf8_bytes(self) -> None:
        self.assertEqual(telegram_lengths("أ"), (1, 1))
        self.assertEqual(telegram_lengths("🙂"), (1, 2))


if __name__ == "__main__":
    unittest.main()
