from __future__ import annotations

import unittest
from pathlib import Path

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates"


def example_block(path: Path) -> str:
    content = path.read_text(encoding="utf-8")
    return content.split("```text\n", maxsplit=1)[1].split("\n```", maxsplit=1)[0]


class EducationalTemplateTests(unittest.TestCase):
    def test_text_template_teaches_a_concept_and_process_without_promo_cta(self) -> None:
        body = example_block(TEMPLATE_DIR / "telegram_text_only.md")
        self.assertIn("ما هي {اسم الأداة}؟", body)
        self.assertIn("كيف تعمل في هذا المثال؟", body)
        self.assertIn("مثال توضيحي:", body)
        self.assertIn("ما الذي ينبغي الانتباه إليه؟", body)
        for promotional_phrase in ("اشترك", "جرّبها", "الأفضل", "شارك تجربتك"):
            self.assertNotIn(promotional_phrase, body)

    def test_photo_template_explains_the_visual_without_promo_cta(self) -> None:
        body = example_block(TEMPLATE_DIR / "telegram_photo_caption.md")
        self.assertIn("المفهوم أو الخطوة التي تشرحها الصورة", body)
        self.assertIn("المعلومة التعليمية:", body)
        for promotional_phrase in ("اشترك", "جرّبها", "الأفضل", "شارك تجربتك"):
            self.assertNotIn(promotional_phrase, body)


if __name__ == "__main__":
    unittest.main()
