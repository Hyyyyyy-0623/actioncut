from __future__ import annotations

import json
import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from actioncut.review import approval_state, record_decision  # noqa: E402
from actioncut.util import ActionCutError, sha256_file, write_json  # noqa: E402


class ReviewGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "tests" / ".tmp" / f"gate_{uuid.uuid4().hex}"
        (self.tmp / "plan").mkdir(parents=True)
        (self.tmp / "review").mkdir(parents=True)
        write_json(self.tmp / "project.json", {"name": "gate-test"})
        (self.tmp / "plan" / "edl.json").write_text('{"version":1,"title":"gate-test"}', encoding="utf-8")
        (self.tmp / "review" / "preview.mp4").write_bytes(b"fake review preview bytes version 1")
        self.manifest = {
            "title": "gate-test",
            "edl_sha256": sha256_file(self.tmp / "plan" / "edl.json"),
            "preview_sha256": sha256_file(self.tmp / "review" / "preview.mp4"),
            "target_output": {"width": 1080, "height": 1920, "fps": 30, "video_bitrate_kbps": 6000},
        }
        write_json(self.tmp / "review" / "review_manifest.json", self.manifest)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pending_until_explicit_review(self):
        state = approval_state(self.tmp)
        self.assertEqual(state["status"], "pending")
        self.assertFalse(state["effective"])
        self.assertFalse((self.tmp / "approval.json").exists())

    def test_approved_receipt_is_bound_to_both_hashes(self):
        state = record_decision(self.tmp, decision="approved", reviewer="tester", note="looks good")
        self.assertEqual(state["status"], "approved")
        self.assertTrue(state["effective"])
        record = json.loads((self.tmp / "approval.json").read_text(encoding="utf-8"))
        self.assertEqual(record["edl_sha256"], self.manifest["edl_sha256"])
        self.assertEqual(record["preview_sha256"], self.manifest["preview_sha256"])
        self.assertEqual(record["reviewer"], "tester")

    def test_edl_change_invalidates_old_approval(self):
        record_decision(self.tmp, decision="approved", reviewer="tester")
        self.assertTrue(approval_state(self.tmp)["effective"])
        with (self.tmp / "plan" / "edl.json").open("a", encoding="utf-8") as handle:
            handle.write("\n")
        state = approval_state(self.tmp)
        self.assertEqual(state["status"], "stale")
        self.assertFalse(state["effective"])
        with self.assertRaises(ActionCutError):
            record_decision(self.tmp, decision="approved", reviewer="tester")

    def test_preview_change_invalidates_old_approval(self):
        record_decision(self.tmp, decision="approved", reviewer="tester")
        (self.tmp / "review" / "preview.mp4").write_bytes(b"changed preview bytes")
        state = approval_state(self.tmp)
        self.assertEqual(state["status"], "stale")
        self.assertFalse(state["effective"])

    def test_rejected_is_effective_but_not_approved(self):
        state = record_decision(self.tmp, decision="rejected", reviewer="tester", note="tighten cut")
        self.assertEqual(state["status"], "rejected")
        self.assertTrue(state["effective"])
        self.assertEqual(state["record"]["decision"], "rejected")

    def test_blank_reviewer_is_rejected_and_writes_nothing(self):
        with self.assertRaises(ActionCutError):
            record_decision(self.tmp, decision="approved", reviewer="   ")
        self.assertFalse((self.tmp / "approval.json").exists())


if __name__ == "__main__":
    unittest.main()

