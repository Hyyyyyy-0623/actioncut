from __future__ import annotations

import csv
import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from actioncut.intake import apply_action_confirmation, read_requirements_file, write_action_guide  # noqa: E402
from actioncut.util import ActionCutError, write_json  # noqa: E402


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "tests" / ".tmp" / f"intake_{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True)
        self.index = {
            "schema_version": 1,
            "source_dir": str(self.tmp),
            "video_count": 1,
            "total_duration": 36.0,
            "videos": [{"video_id": "V001", "filename": "demo.mp4", "path": str(self.tmp / "demo.mp4"), "duration": 36.0}],
        }
        write_json(self.tmp / "project.json", {"name": "intake-test"})
        write_json(self.tmp / "source_index.json", self.index)
        self.events_path = ROOT / "examples" / "demo" / "events.json"
        self.events = json.loads(self.events_path.read_text(encoding="utf-8"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_text_and_csv_requirements_become_readable(self):
        txt = self.tmp / "requirements.txt"
        txt.write_text("目标时长不超过 30 秒。保留第一名冲线。", encoding="utf-8")
        self.assertIn("第一名冲线", read_requirements_file(txt))
        csv_path = self.tmp / "requirements.csv"
        csv_path.write_text("要求项,具体要求,优先级\n时长,不超过30秒,高\n普通动作,1.5倍,中\n", encoding="utf-8-sig")
        rendered = read_requirements_file(csv_path)
        self.assertIn("| 要求项 | 具体要求 | 优先级 |", rendered)
        self.assertIn("不超过30秒", rendered)

    def test_xlsx_requirements_are_read_when_openpyxl_available(self):
        try:
            import openpyxl
        except ModuleNotFoundError:
            self.skipTest("openpyxl not installed")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "剪辑要求"
        ws.append(["动作类型", "识别线索", "处理"])
        ws.append(["重要动作", "冲线", "原速"])
        path = self.tmp / "requirements.xlsx"
        wb.save(path)
        text = read_requirements_file(path)
        self.assertIn("工作表：剪辑要求", text)
        self.assertIn("冲线", text)
        self.assertIn("原速", text)

    def test_word_document_paragraphs_and_tables_are_read(self):
        try:
            from docx import Document
        except ModuleNotFoundError:
            self.skipTest("python-docx not installed")
        document = Document()
        document.add_heading("短视频剪辑要求", level=1)
        document.add_paragraph("保留人物第一次举杯的关键动作，保持原速。")
        table = document.add_table(rows=3, cols=3)
        for r, row in enumerate([["动作类型", "识别线索", "处理"], ["重要动作", "举杯", "1倍原速"], ["普通动作", "入场", "1.5倍"]]):
            for c, value in enumerate(row):
                table.cell(r, c).text = value
        path = self.tmp / "requirements.docx"
        document.save(path)
        text = read_requirements_file(path)
        self.assertIn("要求文档：requirements.docx", text)
        self.assertIn("保留人物第一次举杯的关键动作", text)
        self.assertIn("| 动作类型 | 识别线索 | 处理 |", text)
        self.assertIn("1倍原速", text)

    def test_text_pdf_is_extracted(self):
        try:
            import pypdf  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest("pypdf not installed")

        def make_pdf(path: Path) -> None:
            objects = [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 500 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
                b"<< /Length 65 >>\nstream\nBT /F1 12 Tf 20 120 Td (Keep the key action at 1x speed. Cut idle time.) Tj ET\nendstream",
                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            ]
            out = bytearray(b"%PDF-1.4\n")
            offsets = [0]
            for i, obj in enumerate(objects, start=1):
                offsets.append(len(out))
                out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
            xref = len(out)
            out += f"xref\n0 {len(objects) + 1}\n".encode()
            out += b"0000000000 65535 f \n"
            for offset in offsets[1:]:
                out += f"{offset:010d} 00000 n \n".encode()
            out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
            path.write_bytes(bytes(out))

        path = self.tmp / "requirements.pdf"
        make_pdf(path)
        # Fix /Length if pypdf reports a short stream: it tolerates lengths at least as long as content.
        text = read_requirements_file(path)
        self.assertIn("PDF 第 1 页", text)
        self.assertIn("Keep the key action", text)
        self.assertIn("Cut idle time", text)

    def test_pptx_text_is_extracted_when_available(self):
        try:
            from pptx import Presentation
        except ModuleNotFoundError:
            self.skipTest("python-pptx not installed")
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = "剪辑要求"
        slide.placeholders[1].text = "保留关键动作原速；普通动作1.5倍；去掉等待。"
        path = self.tmp / "requirements.pptx"
        prs.save(path)
        text = read_requirements_file(path)
        self.assertIn("幻灯片 1", text)
        self.assertIn("保留关键动作原速", text)

    def test_action_confirmation_round_trip(self):
        write_json(self.tmp / "events.json", self.events)
        guide = write_action_guide(self.tmp, self.tmp / "events.json")
        csv_path = Path(guide["csv"])
        self.assertTrue(csv_path.is_file())
        self.assertIn("动作区分确认单", Path(guide["markdown"]).read_text(encoding="utf-8"))
        rows = list(csv.reader(csv_path.read_text(encoding="utf-8-sig").splitlines()))
        self.assertEqual(rows[0][0], "事件ID")
        confirm_col = next(i for i, h in enumerate(rows[0]) if "用户确认" in h)
        note_col = next(i for i, h in enumerate(rows[0]) if "备注" in h)
        for row in rows[1:]:
            if row[0] == "E004":
                row[confirm_col] = "重要"
                row[note_col] = "这段等待其实是在酝酿情绪，保留"
            if row[0] == "E003":
                row[confirm_col] = "删除"
        filled = self.tmp / "confirmed.csv"
        with filled.open("w", encoding="utf-8-sig", newline="") as handle:
            csv.writer(handle).writerows(rows)
        out = self.tmp / "events.final.json"
        result = apply_action_confirmation(self.tmp / "events.json", filled, out)
        self.assertEqual(len(result["changes"]), 2)
        final = json.loads(out.read_text(encoding="utf-8"))["events"]
        by_id = {e["id"]: e for e in final}
        self.assertEqual(by_id["E004"]["role"], "important")
        self.assertGreaterEqual(by_id["E004"]["importance"], 4)
        self.assertEqual(by_id["E004"]["role_source"], "user_confirmed")
        self.assertIn("酝酿情绪", by_id["E004"]["user_note"])
        self.assertEqual(by_id["E003"]["role"], "redundant")
        self.assertEqual(by_id["E001"]["role"], "redundant")

    def test_action_confirmation_rejects_unknown_event(self):
        rows = [["事件ID", "用户确认"], ["E999", "重要"]]
        path = self.tmp / "bad.csv"
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            csv.writer(handle).writerows(rows)
        with self.assertRaises(ActionCutError):
            apply_action_confirmation(self.events_path, path, self.tmp / "out.json")


if __name__ == "__main__":
    unittest.main()
