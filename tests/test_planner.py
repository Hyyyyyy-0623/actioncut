from __future__ import annotations

import copy
import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from actioncut.planner import compile_edl, validate_events  # noqa: E402
from actioncut.render import build_filtergraph  # noqa: E402
from actioncut.util import ActionCutError, write_json  # noqa: E402


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "tests" / ".tmp" / f"planner_{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True)
        self.index = {
            "schema_version": 1,
            "source_dir": str(self.tmp),
            "video_count": 1,
            "total_duration": 36.0,
            "videos": [
                {
                    "video_id": "V001",
                    "path": str(self.tmp / "demo.mp4"),
                    "relative_path": "demo.mp4",
                    "filename": "demo.mp4",
                    "duration": 36.0,
                    "width": 1280,
                    "height": 720,
                    "display_width": 1280,
                    "display_height": 720,
                    "fps": 30.0,
                    "has_audio": True,
                }
            ],
        }
        write_json(self.tmp / "project.json", {"name": "planner-test"})
        write_json(self.tmp / "source_index.json", self.index)
        self.brief = json.loads((ROOT / "examples" / "demo" / "brief.json").read_text(encoding="utf-8"))
        self.events = json.loads((ROOT / "examples" / "demo" / "events.json").read_text(encoding="utf-8"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_demo_plan_preserves_key_speeds_and_drops_redundancy(self):
        edl, markdown = compile_edl(self.tmp, self.brief, self.events)
        self.assertEqual([s["event_ids"][0] for s in edl["segments"]], ["E002", "E003", "E005", "E006", "E008", "E009"])
        self.assertEqual({d["event_id"] for d in edl["dropped"]}, {"E001", "E004", "E007"})
        by_id = {s["event_ids"][0]: s for s in edl["segments"]}
        for eid in ("E003", "E006", "E008"):
            self.assertEqual(by_id[eid]["speed"], 1.0)
            self.assertEqual(by_id[eid]["role"], "important")
        for eid in ("E002", "E005", "E009"):
            self.assertGreaterEqual(by_id[eid]["speed"], 1.5)
            self.assertLessEqual(by_id[eid]["speed"], 1.75)
        self.assertAlmostEqual(edl["summary"]["output_duration"], 17.5, delta=0.03)
        self.assertTrue(edl["summary"]["target_check"]["feasible"])
        self.assertEqual(edl["summary"]["important_kept"], 3)
        self.assertEqual(edl["summary"]["redundant_removed"], 3)
        # Segments are contiguous on the output clock and reference source time faithfully.
        for previous, current in zip(edl["segments"], edl["segments"][1:]):
            self.assertAlmostEqual(previous["timeline_out"], current["timeline_in"], places=6)
        self.assertIn("逐事件决策", markdown)
        self.assertEqual(edl["output"]["width"], 1080)
        self.assertEqual(edl["output"]["height"], 1920)
        self.assertEqual(edl["output"]["fps"], 30)
        self.assertEqual(edl["output"]["video_bitrate_kbps"], 6000)
        self.assertAlmostEqual(edl["segments"][0]["source_duration"] / edl["segments"][0]["speed"], edl["segments"][0]["timeline_duration"], places=6)

    def test_impossible_target_reports_infeasible_without_deleting_actions(self):
        brief = copy.deepcopy(self.brief)
        brief["target_duration"] = 10.0
        brief["target_tolerance"] = 0.05
        brief["allow_drop_ordinary"] = False
        edl, _ = compile_edl(self.tmp, brief, self.events)
        self.assertFalse(edl["summary"]["target_check"]["feasible"])
        self.assertEqual(edl["summary"]["target_check"]["status"], "over_target")
        self.assertEqual(len(edl["segments"]), 6)
        self.assertEqual(edl["summary"]["important_kept"], 3)
        self.assertTrue(any("无法" in w for w in edl["warnings"]))
        self.assertEqual({d["event_id"] for d in edl["dropped"]}, {"E001", "E004", "E007"})

    def test_exact_target_underfill_is_flagged_not_padded(self):
        brief = copy.deepcopy(self.brief)
        brief["target_duration"] = 20.0
        brief["target_mode"] = "exact"
        edl, _ = compile_edl(self.tmp, brief, self.events)
        self.assertFalse(edl["summary"]["target_check"]["feasible"])
        self.assertEqual(edl["summary"]["target_check"]["status"], "under_target")
        self.assertEqual(len(edl["segments"]), 6)
        self.assertTrue(any("不会" in w for w in edl["warnings"]))

    def test_validation_rejects_overlap_duplicate_and_out_of_bounds(self):
        overlap = copy.deepcopy(self.events)
        overlap["events"][2]["start"] = 6.9
        with self.assertRaises(ActionCutError):
            validate_events(overlap, self.index)
        duplicate = copy.deepcopy(self.events)
        duplicate["events"][1]["id"] = "E001"
        with self.assertRaises(ActionCutError):
            validate_events(duplicate, self.index)
        out_of_bounds = copy.deepcopy(self.events)
        out_of_bounds["events"][-1]["end"] = 39.0
        with self.assertRaises(ActionCutError):
            validate_events(out_of_bounds, self.index)

    def test_per_event_blur_pad_framing_is_honored(self):
        events = copy.deepcopy(self.events)
        events["events"][-1]["framing"] = "blur_pad"
        edl, _ = compile_edl(self.tmp, self.brief, events)
        by_id = {s["event_ids"][0]: s for s in edl["segments"]}
        self.assertEqual(by_id["E009"]["framing"]["mode"], "blur_pad")
        self.assertEqual(by_id["E008"]["framing"]["mode"], "crop")

    def test_filtergraph_has_vertical_crop_speed_and_audio(self):
        edl, _ = compile_edl(self.tmp, self.brief, self.events)
        source = self.tmp / "demo.mp4"
        source.write_bytes(b"placeholder")
        graph, inputs = build_filtergraph(edl, self.index, 1080, 1920, 30)
        self.assertEqual(inputs, [source])
        self.assertIn("scale=1080:1920:force_original_aspect_ratio=increase", graph)
        self.assertIn("crop=1080:1920", graph)
        self.assertIn("atempo=1.5714", graph)
        self.assertIn("concat=n=6:v=1:a=1[vout][aout]", graph)
        self.assertNotIn("boxblur", graph)
        edl["segments"][-1]["framing"]["mode"] = "blur_pad"
        graph, _ = build_filtergraph(edl, self.index, 1080, 1920, 30)
        self.assertIn("boxblur=", graph)
        self.assertIn("overlay=(W-w)/2:(H-h)/2", graph)

    def test_audio_fade_in_out_is_applied_on_each_cut(self):
        brief = copy.deepcopy(self.brief)
        brief["audio_fade_in_seconds"] = 0.04
        brief["audio_fade_out_seconds"] = 0.08
        edl, _ = compile_edl(self.tmp, brief, self.events)
        self.assertEqual(edl["output"]["audio_fade_in_seconds"], 0.04)
        self.assertEqual(edl["output"]["audio_fade_out_seconds"], 0.08)
        (self.tmp / "demo.mp4").write_bytes(b"placeholder")
        graph, _ = build_filtergraph(edl, self.index, 1080, 1920, 30)
        self.assertEqual(graph.count("afade=t=in:st=0:d=0.04"), 6)
        self.assertEqual(graph.count("afade=t=out:st="), 6)
        self.assertIn("afade=t=out:st=1.829126:d=0.08", graph)


if __name__ == "__main__":
    unittest.main()
