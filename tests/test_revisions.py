from __future__ import annotations

import shutil
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from actioncut.revisions import (  # noqa: E402
    finalize_revision_published,
    get_revision_state,
    list_revision_requests,
    record_revision_request,
    resume_partial_revision,
)
from actioncut.util import ActionCutError, read_json, write_json  # noqa: E402


class RevisionStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / "tests" / ".tmp" / f"revision_{uuid.uuid4().hex}"
        self.tmp.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_initial_state_is_unsubmitted_v1(self):
        state = get_revision_state(self.tmp)
        self.assertEqual(state["status"], "unsubmitted")
        self.assertEqual(state["current_version"], 1)
        self.assertEqual(state["current_label"], "v1")
        self.assertIsNone(state["active_request"])

    def test_submit_marks_modifying_and_archives_old_approval(self):
        write_json(self.tmp / "approval.json", {"decision": "approved", "reviewer": "old"})
        state = record_revision_request(self.tmp, reviewer="nyh", note="每个超过5s的跳切都使用交叉叠化转场")
        self.assertEqual(state["status"], "modifying")
        self.assertEqual(state["active_request"]["to_version"], 2)
        self.assertEqual(state["active_request"]["note"], "每个超过5s的跳切都使用交叉叠化转场")
        self.assertFalse((self.tmp / "approval.json").exists())
        archived = list((self.tmp / "revisions" / "archived_approvals").glob("*.json"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(read_json(archived[0])["decision"], "approved")
        self.assertTrue(list((self.tmp / "revisions" / "requests").glob("REQ-*.json")))

    def test_only_one_request_can_be_modifying(self):
        record_revision_request(self.tmp, reviewer="tester", note="first change")
        with self.assertRaises(ActionCutError):
            record_revision_request(self.tmp, reviewer="tester", note="second change")
        self.assertEqual(get_revision_state(self.tmp)["active_request"]["note"], "first change")

    def test_completion_assigns_next_version_then_allows_next_cycle(self):
        record_revision_request(self.tmp, reviewer="tester", note="change one")
        # UI-only republishes are idempotent while a request is still in progress.
        self.assertEqual(get_revision_state(self.tmp)["current_version"], 1)
        state = finalize_revision_published(self.tmp, summary="new export", preview_sha256="abc123")
        self.assertEqual(state["status"], "modified")
        self.assertEqual(state["current_version"], 2)
        self.assertEqual(state["current_label"], "v2")
        self.assertIsNone(state["active_request"])
        self.assertEqual(state["last_request"]["result_label"], "v2")
        self.assertEqual(state["last_request"]["status"], "completed")
        again = finalize_revision_published(self.tmp, summary="same", preview_sha256="abc123")
        self.assertEqual(again["current_version"], 2)
        nxt = record_revision_request(self.tmp, reviewer="tester", note="change two", auto_recut=True, duration_request={"mode": "at_most", "target_seconds": 120})
        self.assertEqual(nxt["status"], "modifying")
        self.assertEqual(nxt["active_request"]["to_version"], 3)
        self.assertTrue(nxt["active_request"]["auto_recut"])
        done = finalize_revision_published(self.tmp, summary="v3 export", preview_sha256="def456")
        self.assertEqual(done["status"], "modified")
        self.assertEqual(done["current_label"], "v3")

    def test_empty_modification_request_rejected(self):
        with self.assertRaises(ActionCutError):
            record_revision_request(self.tmp, reviewer="tester", note="")
        self.assertEqual(get_revision_state(self.tmp)["status"], "unsubmitted")

    def test_history_keeps_all_requests_with_version_and_result(self):
        first = record_revision_request(self.tmp, reviewer="nyh", note="每个超过5s的跳切都使用交叉叠化转场")
        finalize_revision_published(self.tmp, summary="v2", preview_sha256="p2")
        record_revision_request(self.tmp, reviewer="nyh", note="保留所有：展示材料、完成挑选材料、完成裁剪、开始写字、准备结束写字")
        finalize_revision_published(self.tmp, summary="v3 partial", preview_sha256="p3", partial=True, result_note="只补回一处裁剪动作，其余尚未核实。")
        history = list_revision_requests(self.tmp)
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0]["request_id"], first["active_request"]["request_id"])
        self.assertEqual(history[0]["status"], "completed")
        self.assertEqual(history[0]["result_label"], "v2")
        self.assertEqual(history[1]["status"], "partial")
        self.assertEqual(history[1]["result_label"], "v3")
        self.assertEqual(history[1]["reviewer"], "nyh")
        self.assertEqual(history[1]["note"], "保留所有：展示材料、完成挑选材料、完成裁剪、开始写字、准备结束写字")
        self.assertIn("只补回一处", history[1]["result_note"])
        # The durable per-request file is updated, not only the in-memory state.
        self.assertEqual(read_json(self.tmp / "revisions" / "requests" / f"{history[1]['request_id']}.json")["status"], "partial")

    def test_resume_partial_keeps_same_opinion_and_targets_next_version(self):
        rec = record_revision_request(self.tmp, reviewer="nyh", note="保留所有：五类动作")
        rid = rec["active_request"]["request_id"]
        finalize_revision_published(self.tmp, summary="v2 partial", preview_sha256="p2", partial=True, result_note="部分完成说明")
        state = resume_partial_revision(self.tmp, progress_message="继续用已有标注核对")
        self.assertEqual(state["status"], "modifying")
        self.assertEqual(state["active_request"]["request_id"], rid)
        self.assertEqual(state["active_request"]["to_version"], 3)
        self.assertEqual(state["active_request"]["previous_result_note"], "部分完成说明")
        history = list_revision_requests(self.tmp)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["status"], "modifying")
        self.assertNotIn("result_note", history[0])
        final = finalize_revision_published(self.tmp, summary="v3 final", preview_sha256="p3", result_note="本轮补完已核实的候选，仍有未核实项。")
        self.assertEqual(final["current_label"], "v3")
        self.assertEqual(final["last_request"]["status"], "completed")
        self.assertEqual(list_revision_requests(self.tmp)[0]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
