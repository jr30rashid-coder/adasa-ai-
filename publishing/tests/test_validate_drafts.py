from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from validate_drafts import DEFAULT_BUNDLE, telegram_lengths, validate_document  # noqa: E402


class DraftValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.document = json.loads(DEFAULT_BUNDLE.read_text(encoding="utf-8"))

    def test_current_bundle_is_valid(self) -> None:
        self.assertEqual(validate_document(self.document), [])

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

    def test_counts_unicode_code_points_and_utf16_units_not_utf8_bytes(self) -> None:
        self.assertEqual(telegram_lengths("أ"), (1, 1))
        self.assertEqual(telegram_lengths("🙂"), (1, 2))


if __name__ == "__main__":
    unittest.main()
