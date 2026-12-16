from __future__ import annotations

import json
import unittest
from pathlib import Path

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"
DRAFT_FILE = Path(__file__).resolve().parents[1] / "drafts" / "telegram_tools_2026-12-12.json"


def example_block(path: Path) -> str:
    content = path.read_text(encoding="utf-8")
    return content.split("```text\n", maxsplit=1)[1].split("\n```", maxsplit=1)[0]


class EducationalTemplateTests(unittest.TestCase):
    def test_text_template_teaches_a_concept_and_process_without_promo_cta(self) -> None:
        body = example_block(TEMPLATE_DIR / "telegram_text_only.md")
        self.assertIn("ما هي {اسم الأداة}؟", body)
        self.assertIn("كيف تعمل؟", body)
        self.assertIn("مثال تطبيقي (توضيحي):", body)
        self.assertIn("الخلاصة:", body)
        for promotional_phrase in ("اشترك", "جرّبها", "الأفضل", "شارك تجربتك"):
            self.assertNotIn(promotional_phrase, body)

    def test_photo_template_requires_an_example_and_verification_without_promo_cta(self) -> None:
        body = example_block(TEMPLATE_DIR / "telegram_photo_caption.md")
        self.assertIn("عنوان يشرح مفهومًا أو سؤالًا محددًا", body)
        self.assertIn("مثال تدريبي (افتراضي):", body)
        self.assertIn("طريقة للتحقق من المخرج", body)
        for promotional_phrase in ("اشترك", "جرّبها", "الأفضل", "شارك تجربتك"):
            self.assertNotIn(promotional_phrase, body)

    def test_coding_photo_drafts_are_educational_and_still_unapproved(self) -> None:
        document = json.loads(DRAFT_FILE.read_text(encoding="utf-8"))
        posts = document["posts"]
        self.assertEqual(len(posts), 10)

        for post in posts:
            with self.subTest(tool_id=post["tool_id"]):
                caption = post["photo_caption"]
                self.assertEqual(post["status"], "draft")
                self.assertIs(post["approved_for_publication"], False)
                self.assertIn("مثال", caption)
                self.assertTrue(any(label in caption for label in ("المصدر الرسمي:", "مصادر رسمية:")))
                self.assertIn(post["official_url"], caption)
                self.assertRegex(caption, r"(?m)^[١٢٣٤]\)")
                self.assertTrue(
                    any(word in caption for word in ("افحص", "اختبر", "راجع", "تحقق", "شغّل")),
                    "Every educational caption should include a verification or review action.",
                )


if __name__ == "__main__":
    unittest.main()
