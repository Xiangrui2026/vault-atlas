import io
import json
import sys
import unittest
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import mineru


class TestMineruCleaning(unittest.TestCase):
    def test_clean_markdown_normalizes_math_images_and_noise(self):
        raw = (
            "<!-- watermark -->\n\n"
            "- 12 -\n\n"
            "Consider the contin-\n"
            "uous function \\(f(x)\\).\n\n"
            "\\[ \\int_0^1 f(x)\\,dx = 1 \\]\n\n"
            "![Fig 1](images/fig1.png)\n\n"
            "12\n"
        )
        cleaned, stats = mineru.clean_markdown(raw, {"images/fig1.png": "assets/p0012_fig1.png"})
        self.assertNotIn("watermark", cleaned)
        self.assertNotIn("- 12 -", cleaned)
        self.assertIn("continuous function $f(x)$.", cleaned)
        self.assertIn("$$\n\\int_0^1 f(x)\\,dx = 1\n$$", cleaned)
        self.assertIn("![Fig 1](assets/p0012_fig1.png)", cleaned)
        self.assertEqual(stats["comments_removed"], 1)
        self.assertEqual(stats["page_nums_removed"], 2)
        self.assertEqual(stats["inline_math_normalized"], 1)
        self.assertEqual(stats["display_math_normalized"], 1)
        self.assertEqual(stats["hyphens_joined"], 1)
        self.assertEqual(stats["images_rewritten"], 1)

    def test_extract_zip_splits_pages_and_drops_headers_footers(self):
        buf = io.BytesIO()
        content_list = [
            {"type": "header", "text": "Chapter 1", "page_idx": 0},
            {"type": "text", "text": "Section Title", "text_level": 2, "page_idx": 0},
            {"type": "equation", "text": "E = mc^2", "page_idx": 0},
            {"type": "footer", "text": "241", "page_idx": 0},
            {"type": "page_number", "text": "241", "page_idx": 0},
            {"type": "text", "text": "Next page body", "page_idx": 1},
            {"type": "image", "img_path": "images/mol.png", "image_caption": ["Benzene"], "page_idx": 1},
        ]
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("full.md", "# Raw")
            zf.writestr("doc_content_list.json", json.dumps(content_list))
            zf.writestr("images/mol.png", b"\x89PNG\r\n\x1a\n")

        raw_md, cl, cl_name, images, per_page = mineru._extract_zip_artifacts(buf.getvalue(), 10, 11)
        self.assertEqual(raw_md, "# Raw")
        self.assertEqual(cl_name, "doc_content_list.json")
        self.assertIsNotNone(cl)
        self.assertIn("images/mol.png", images)
        self.assertNotIn("Chapter 1", per_page[0])
        self.assertNotIn("241", per_page[0])
        self.assertIn("## Section Title", per_page[0])
        self.assertIn("$$\nE = mc^2\n$$", per_page[0])
        self.assertIn("Next page body", per_page[1])
        self.assertIn("![Benzene](images/mol.png)", per_page[1])


if __name__ == "__main__":
    unittest.main()
