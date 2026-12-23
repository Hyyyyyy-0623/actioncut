from __future__ import annotations

import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from actioncut.multi_review import publish_dates_gallery  # noqa: E402


class MultiDateGalleryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "tests" / ".tmp" / f"dates_{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True)
        self.entries = []
        for slug, date in (("1014", "10.14"), ("1027", "10.27")):
            child = self.tmp / slug / "review"
            child.mkdir(parents=True)
            payload = {
                "title": f"{date}手帐 · 单日粗剪检视",
                "manifest": {"preview_sha256": f"sha-{slug}"},
                "preview": {"duration": 168.5 if slug == "1014" else 177.3, "width": 720, "height": 1280, "fps": 30},
                "stats": {"clip_count": 22 if slug == "1014" else 30, "target_seconds": 180, "source_duration": 1000.0, "source_clip_count": 2 if slug == "1014" else 1},
                "approval": {"status": "pending", "effective": False},
                "revision": {"current_label": "v1", "status": "unsubmitted"},
                "jianying": {"clip_count": 22, "target_seconds": 180},
                "applied_summary": ["仅用本日素材", "实际不足180秒"],
                "note": "单日粗剪检视",
            }
            html = "<script>const D=" + json.dumps(payload, ensure_ascii=False) + '; const $=s=>s;</script>'
            (child / "index.html").write_text(html, encoding="utf-8")
            (child / "preview.mp4").write_bytes(b"proxy-" + slug.encode())
            (child / "poster.jpg").write_bytes(b"poster-" + slug.encode())
            self.entries.append({"slug": slug, "date": date, "project": slug, "source_files": [f"{date}.mp4"], "review_url": f"http://127.0.0.1:{8771 if slug == '1014' else 8773}/"})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_gallery_aggregates_all_dates_and_links_media(self):
        payload = publish_dates_gallery(self.tmp, self.entries)
        self.assertEqual(len(payload["dates"]), 2)
        self.assertEqual([d["slug"] for d in payload["dates"]], ["1014", "1027"])
        self.assertEqual(payload["dates"][0]["duration"], 168.5)
        self.assertEqual(payload["dates"][1]["source_clip_count"], 1)
        self.assertTrue((self.tmp / "review" / "index.html").is_file())
        self.assertTrue((self.tmp / "review" / "videos" / "1014.mp4").is_file())
        self.assertTrue((self.tmp / "review" / "assets" / "1027_poster.jpg").is_file())
        html = (self.tmp / "review" / "index.html").read_text(encoding="utf-8")
        self.assertIn('const G={', html)
        self.assertNotIn("__GALLERY_DATA__", html)
        self.assertIn("10.14", html)
        self.assertIn("10.27", html)


if __name__ == "__main__":
    unittest.main()
