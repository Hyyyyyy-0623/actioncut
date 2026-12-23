from __future__ import annotations

import io
import json
import shutil
import sys
import unittest
import uuid
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from actioncut.cli import main  # noqa: E402
from actioncut.requirements import collect_all_requirements, format_requirements_text, save_applied_requirements  # noqa: E402
from actioncut.revisions import finalize_revision_published, record_revision_request  # noqa: E402
from actioncut.util import write_json  # noqa: E402


class CollectAllRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "tests" / ".tmp" / f"reqs_{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_empty_project_reports_no_requirements(self):
        data = collect_all_requirements(self.tmp)
        self.assertEqual(data["total"], 0)
        self.assertIn("尚未提交任何剪辑要求", format_requirements_text(data))

    def test_collects_initial_applied_revisions_and_rejection_without_loss(self):
        write_json(
            self.tmp / "intake.json",
            {
                "title": "手帐动作精剪",
                "requirements_text": "每天的素材生成一条视频，3分钟以内；重要动作不可删。",
                "submitted_at": "2026-12-20T09:00:00",
                "reviewer": "nyh",
            },
        )
        write_json(
            self.tmp / "brief.json",
            {
                "title": "手帐动作精剪",
                "theme": "手工过程与成品展示",
                "target_duration": 180,
                "target_mode": "at_most",
                "policy": {"important": {"action": "keep", "speed": 1.0}, "ordinary": {"action": "speed", "speed": 1.5}},
                "keep_original_audio": True,
            },
        )
        save_applied_requirements(
            self.tmp,
            ["箭头保持原速不跳切", "撕纸 2×，小字正文 10×", "换页保留 2–3 秒"],
            version="v1",
        )
        req1 = record_revision_request(self.tmp, reviewer="nyh", note="每个超过5s的跳切都使用交叉叠化转场")
        finalize_revision_published(self.tmp, summary="v2", preview_sha256="p2")
        req2 = record_revision_request(
            self.tmp,
            reviewer="nyh",
            note="保留所有：展示材料、完成挑选材料、完成裁剪、开始写字、准备结束写字",
        )
        finalize_revision_published(self.tmp, summary="v3 partial", preview_sha256="p3", partial=True, result_note="只补回一处裁剪动作")
        write_json(
            self.tmp / "review" / "decision.json",
            {
                "decision": "rejected",
                "reviewer": "nyh",
                "note": "第二页小字停留太短，请再留一点。",
                "decided_at": "2026-12-23T20:10:00",
            },
        )

        data = collect_all_requirements(self.tmp)
        texts = [row["text"] for row in data["all"]]
        self.assertEqual(data["by_source"]["intake"], 1)
        self.assertEqual(data["by_source"]["applied"], 3)
        self.assertEqual(data["by_source"]["revision"], 2)
        self.assertEqual(data["by_source"]["decision"], 1)
        self.assertGreaterEqual(data["by_source"]["brief"], 5)
        for expected in (
            "每天的素材生成一条视频，3分钟以内；重要动作不可删。",
            "不超过 180 秒",
            "箭头保持原速不跳切",
            "撕纸 2×，小字正文 10×",
            "换页保留 2–3 秒",
            "每个超过5s的跳切都使用交叉叠化转场",
            "保留所有：展示材料、完成挑选材料、完成裁剪、开始写字、准备结束写字",
            "第二页小字停留太短，请再留一点。",
        ):
            self.assertIn(expected, texts)

        by_request = {row["request_id"]: row for row in data["all"] if row.get("request_id")}
        self.assertEqual(by_request[req1["active_request"]["request_id"]]["status"], "已修改")
        self.assertEqual(by_request[req2["active_request"]["request_id"]]["status"], "部分修改（未全部落实）")
        self.assertIn("只补回一处裁剪动作", by_request[req2["active_request"]["request_id"]]["result_note"])
        self.assertEqual([row["seq"] for row in data["all"]], list(range(1, data["total"] + 1)))

        rendered = format_requirements_text(data)
        self.assertIn(f"共 {data['total']} 条", rendered)
        self.assertIn("每个超过5s的跳切都使用交叉叠化转场", rendered)
        self.assertIn("部分修改（未全部落实）", rendered)

    def test_duration_auto_recut_parameters_are_also_listed(self):
        record_revision_request(
            self.tmp,
            reviewer="nyh",
            note="",
            auto_recut=True,
            duration_request={"mode": "at_most", "target_seconds": 170, "allow_speedup": True, "max_speed": 10, "allow_drop_ordinary": True},
        )
        data = collect_all_requirements(self.tmp)
        texts = [row["text"] for row in data["all"]]
        self.assertTrue(any("时长模式=at_most" in t and "目标=170s" in t for t in texts))
        self.assertTrue(any("允许提速至 10×" in t for t in texts))
        self.assertTrue(any("允许舍弃低重要性普通动作" in t for t in texts))
        self.assertEqual(data["by_source"]["revision"], 1)

    def test_applied_summary_falls_back_to_published_review_html(self):
        (self.tmp / "review").mkdir(exist_ok=True)
        payload = {"title": "t", "applied_summary": ["仅用本日素材", "换页不少于2秒"]}
        (self.tmp / "review" / "index.html").write_text(
            "<script>const D=" + json.dumps(payload, ensure_ascii=False) + "; const $=s=>s;</script>",
            encoding="utf-8",
        )
        data = collect_all_requirements(self.tmp)
        self.assertEqual(data["by_source"]["applied"], 2)
        self.assertIn("仅用本日素材", [row["text"] for row in data["all"]])

    def test_repeated_submissions_are_preserved_and_flagged(self):
        save_applied_requirements(self.tmp, ["同一条要求"], version="v1")
        first = record_revision_request(self.tmp, reviewer="nyh", note="同一条要求")
        finalize_revision_published(self.tmp, summary="v2")
        second = record_revision_request(self.tmp, reviewer="nyh", note="同一条要求")
        data = collect_all_requirements(self.tmp)
        matches = [row for row in data["all"] if row["text"] == "同一条要求"]
        self.assertEqual(len(matches), 3)
        self.assertNotIn("duplicate_of", matches[0])
        self.assertEqual(matches[1]["request_id"], first["active_request"]["request_id"])
        self.assertEqual(matches[2]["request_id"], second["active_request"]["request_id"])
        self.assertEqual(matches[2]["duplicate_of"], matches[0]["seq"])

    def test_cli_requirements_prints_full_checklist(self):
        write_json(self.tmp / "brief.json", {"title": "测试", "theme": "只在当前测试中展示全部剪辑要求"})
        out = self.tmp / "checklist.txt"
        with mock.patch("sys.stdout", new=io.StringIO()) as buf:
            rc = main(["requirements", "--project", str(self.tmp)])
        self.assertEqual(rc, 0)
        self.assertIn("只在当前测试中展示全部剪辑要求", buf.getvalue())
        self.assertEqual(main(["requirements", "--project", str(self.tmp), "--out", str(out)]), 0)
        self.assertIn("只在当前测试中展示全部剪辑要求", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
