"""A long-lived unresolved tool call needs independent child-process evidence."""
import copy
from contextlib import nullcontext
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import activity
import pi_integration
import team
from telemetry import utc


class PendingSubagentRegression(unittest.TestCase):
    def evidence(self, completed=False):
        task = "Check the actual child output and report findings. " * 70
        parent = {"id": "pi:parent", "jobId": "pb-one", "session": "parent-session", "startedAt": utc(100),
                  "status": "running", "name": "Pi Bridge", "project": None, "profile": "pixel", "href": None}
        records = [{"type": "message", "timestamp": 200.453, "message": {"role": "assistant", "content": [
            {"type": "toolCall", "name": "subagent", "id": "call-one", "arguments": {"agent": "explorer", "task": task}}]}}]
        if completed:
            records.append({"type": "message", "timestamp": 300, "message": {"role": "toolResult", "toolName": "subagent",
                "toolCallId": "call-one", "details": {"output": "done", "exitCode": 0}}})
        nodes, _, _ = pi_integration.open_agent_runs(parent, records, True, set(), lambda at: True)
        child = team.subagent_node(nodes[0], "pi_job:pb-one", 700)
        nested = {"id": "pid:2381581", "name": None, "state": "processing_context", "detail": "session progress",
                  "since_ts": utc(699), "last_progress_ts": utc(699), "nested": []}
        proof = {"pid:2381581": {"pid": 2381581, "alive": True, "started_at": utc(202.1), "sibling_count": 1,
                                "session_identity": {"session_id": "child-session"}}}
        job = {"job_id": "pb-one", "open": True, "session": "parent-session",
               "activity": {"state": "waiting_subagent", "nested": [nested]}}
        session = {"session_id": "child-session", "started_at": 200.787,
                   "session_path": str(Path("sessions/subagents/child.jsonl").resolve()),
                   "first_user_text": "Wrapper instruction: " + task + "\nReturn evidence."}
        return child, job, session, task, proof

    def test_long_transcript_unknown_becomes_live_only_with_exact_independent_task_match(self):
        child, job, session, task, proof = self.evidence()
        self.assertEqual(child["status"], "unknown")
        self.assertFalse(child["active"])
        self.assertTrue(child["observed"] and child["call_pending"] and child["current_call"])
        activity.correlate_subagent_activity([child], job, [session], process_evidence=proof)
        self.assertEqual((child["status"], child["active"], child["activity"]["state"]), ("running", True, "processing_context"))
        self.assertEqual(child["process_evidence"]["pid"], 2381581)
        self.assertEqual(child["process_evidence"]["session_id"], "child-session")
        self.assertNotIn(task, json.dumps(child))
        edge = {"kind": "delegate", "from": "pi_job:pb-one", "to": child["id"], "active": False}
        team.sync_activity([child], [job], 700, edges=[edge])
        self.assertTrue(edge["active"])
        job["activity"]["nested"] = []
        activity.correlate_subagent_activity([child], job, [session], process_evidence=proof)
        self.assertFalse(child["active"])
        self.assertEqual(child["status"], "unknown")

    def test_collection_wires_live_process_and_session_evidence_to_existing_child(self):
        child, job, session, _, _ = self.evidence()
        tree = {100: (1, 100, "python3 -m pi_bridge.runner --job pb-one"),
                101: (100, 101, "/usr/local/bin/pi --session parent-session"),
                2381581: (101, 202.1, "/usr/local/bin/pi --session child-session")}
        document = {"job_id": "pb-one", "status": "running", "created_at": 100,
                    "origin": {"profile": "pixel"}, "pi_session_id": "parent-session",
                    "last_run": {"pid": 100}, "turns": [{"pi_pid": 101}], "watchdog": {"state": "healthy"}}
        sources = activity.ActivitySources(
            scan=lambda: {"tree": tree, "homes": {}, "attribution": "ok"}, streams=lambda: [],
            fallback_streams=lambda pids: [], job_document=lambda ident: document,
            child_process_session=lambda pid, start, deadline: {"session_id": "child-session"},
            session_ages=lambda *args: {"own": {"parent": 1}, "children": {"child": 1}, "names": {}, "child_sessions": [session]})
        with patch.object(activity, "_boot_time", return_value=(None, 100)):
            activity.collect_activity(SimpleNamespace(hermes_home=Path("unused"), vllm_origin="http://10.0.0.5:8000"),
                                      [job], [child], {"running": 1}, 700, sources=sources)
        self.assertEqual(job["activity"]["state"], "waiting_subagent")
        self.assertEqual((child["active"], child["status"]), (True, "running"))
        self.assertEqual(child["activity"]["state"], "processing_context")
        self.assertEqual(set(job["activity"]["nested"][0]),
                         {"id", "name", "state", "detail", "since_ts", "last_progress_ts", "nested"})
        self.assertNotIn("process_evidence", json.dumps(job["activity"]))
        self.assertIn("process_evidence", child)

    def test_approximate_time_or_similar_task_is_not_identity(self):
        child, job, session, _, proof = self.evidence()
        session["first_user_text"] = session["first_user_text"].replace("findings", "different findings")
        activity.correlate_subagent_activity([child], job, [session], process_evidence=proof)
        self.assertFalse(child["active"])
        self.assertEqual(child["status"], "unknown")
        self.assertTrue(child["current_call"])

    def test_ambiguous_calls_sessions_or_parallel_processes_stay_unknown(self):
        for variant in ("calls", "sessions", "processes", "different_job", "different_parent_session", "closed_job", "old_process"):
            with self.subTest(variant=variant):
                child, job, session, _, proof = self.evidence()
                nodes, sessions = [child], [session]
                if variant == "calls":
                    nodes.append({**copy.deepcopy(child), "id": "subagent:other", "call_id": "call-other"})
                elif variant == "sessions":
                    sessions.append(dict(session))
                elif variant == "processes":
                    proof["pid:2381581"]["sibling_count"] = 2
                elif variant == "different_job":
                    job["job_id"] = "pb-other"
                elif variant == "different_parent_session":
                    job["session"] = "other-parent"
                elif variant == "closed_job":
                    job["open"] = False
                else:
                    proof["pid:2381581"]["started_at"] = utc(100)
                activity.correlate_subagent_activity(nodes, job, sessions, process_evidence=proof)
                self.assertFalse(child["active"])
                self.assertEqual(child["status"], "unknown")

    def test_completed_call_cannot_be_revived(self):
        child, job, session, _, proof = self.evidence(completed=True)
        self.assertFalse(child["call_pending"] or child["current_call"])
        activity.correlate_subagent_activity([child], job, [session], process_evidence=proof)
        self.assertEqual(child["status"], "completed")
        self.assertFalse(child["active"])

    def test_exact_task_cannot_override_missing_or_conflicting_process_session(self):
        for variant in ("absent", "wrong_id", "wrong_path", "conflicting_fd", "wrong_id_matching_fd"):
            with self.subTest(variant=variant):
                child, job, session, _, proof = self.evidence()
                identity = {"session_id": "child-session"}
                if variant == "absent":
                    identity = None
                elif variant == "wrong_id":
                    identity["session_id"] = "DIFFERENT-child-session"
                elif variant == "wrong_path":
                    identity = {"session_path": str(Path("different.jsonl").resolve())}
                elif variant == "conflicting_fd":
                    identity["fd_paths"] = [str(Path("different.jsonl").resolve())]
                else:
                    identity.update(session_id="DIFFERENT-child-session", fd_paths=[session["session_path"]], fd_complete=True)
                proof["pid:2381581"]["session_identity"] = identity
                activity.correlate_subagent_activity([child], job, [session], process_evidence=proof)
                self.assertEqual((child["active"], child["status"]), (False, "unknown"))
                self.assertTrue(child["observed"] and child["current_call"] and child["call_pending"])

    def test_fd_only_identity_requires_exact_unique_complete_evidence(self):
        for variant in ("exact", "wrong", "multiple", "incomplete", "empty"):
            with self.subTest(variant=variant):
                child, job, session, task, proof = self.evidence()
                paths = [session["session_path"]]
                if variant == "wrong":
                    paths = [str(Path("different.jsonl").resolve())]
                elif variant == "multiple":
                    paths.append(str(Path("different.jsonl").resolve()))
                elif variant == "empty":
                    paths = []
                proof["pid:2381581"]["session_identity"] = {"fd_paths": paths, "fd_complete": variant != "incomplete"}
                activity.correlate_subagent_activity([child], job, [session], process_evidence=proof)
                self.assertEqual(child["active"], variant == "exact")
                if variant == "exact":
                    self.assertNotIn(session["session_path"], json.dumps(child["process_evidence"]))
                    self.assertNotIn(task, json.dumps(child))

    def test_standalone_current_pending_retains_existing_waiting_route_without_owner(self):
        parent = {"id": "pi:standalone", "jobId": None, "session": "session", "startedAt": utc(100),
                  "status": "running", "name": "Pi", "project": None, "profile": None, "href": None}
        records = [{"type": "message", "timestamp": 200, "message": {"role": "assistant", "content": [
            {"type": "toolCall", "name": "subagent", "id": "call", "arguments": {"agent": "explorer", "task": "task"}}]}}]
        for uncertain in (False, True):
            nodes, _, _ = pi_integration.open_agent_runs(parent, records, uncertain, set(), lambda at: True)
            self.assertEqual((nodes[0]["active"], nodes[0]["status"]), (not uncertain, "unknown" if uncertain else "waiting"))
            self.assertIsNone(nodes[0]["profile"])
            self.assertIsNone(nodes[0]["jobId"])

    def test_an_older_unanswered_call_is_not_claimed_as_current(self):
        parent = {"id": "pi:parent", "jobId": "pb-one", "session": "parent-session", "startedAt": utc(100),
                  "status": "running", "name": "Pi Bridge", "project": None, "profile": "pixel", "href": None}
        records = [{"type": "message", "timestamp": 200, "message": {"role": "assistant", "content": [
            {"type": "toolCall", "name": "subagent", "id": "old-call", "arguments": {"agent": "explorer", "task": "old task"}}]}},
            {"type": "message", "timestamp": 300, "message": {"role": "user", "content": "A later independent turn"}}]
        nodes, _, _ = pi_integration.open_agent_runs(parent, records, True, set(), lambda at: True)
        self.assertTrue(nodes[0]["observed"] and nodes[0]["call_pending"])
        self.assertFalse(nodes[0]["current_call"] or nodes[0]["active"])

    def test_closed_jobs_do_not_read_private_child_tasks(self):
        child, job, _, _, _ = self.evidence()
        job["open"] = False
        sources = activity.ActivitySources(
            scan=lambda: {"tree": {}, "homes": {}, "attribution": "ok"}, streams=lambda: [],
            fallback_streams=lambda pids: [], job_document=lambda ident: {"job_id": ident, "status": "completed"},
            session_ages=lambda *args: {"child_session_files": [Path("must-not-be-read.jsonl")]})
        with patch.object(activity, "_boot_time", return_value=(None, 100)), \
             patch.object(activity, "subagent_session_evidence") as reader:
            activity.collect_activity(SimpleNamespace(hermes_home=Path("unused"), vllm_origin=None),
                                      [job], [child], {}, 700, sources=sources)
            reader.assert_not_called()
        self.assertFalse(child["active"])

    def test_child_session_head_is_read_bounded_even_when_file_is_long(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "child.jsonl"
            task = "Verify the actual child result. " * 100
            records = [{"type": "session", "id": "child-session", "timestamp": utc(200.787)},
                       {"type": "message", "message": {"role": "user", "content": [{"type": "text", "text": task}]}}]
            path.write_text("".join(json.dumps(row) + "\n" for row in records) + "x" * (600 * 1024), encoding="utf-8")
            evidence = activity.subagent_session_evidence(path)
            self.assertEqual(evidence["first_user_text"], task)
            self.assertEqual(evidence["session_id"], "child-session")


class ChildProcessSessionReaderRegression(unittest.TestCase):
    def read(self, raw, targets=(), starts=(202.1, 202.1)):
        path = str(Path("sessions/subagents/child.jsonl").resolve())
        entries = [SimpleNamespace(name=str(index)) for index in range(len(targets))]
        with patch.object(activity, "_boot_time", return_value=(0, 100)), \
             patch.object(activity, "_proc_parent_start", side_effect=[(101, start) for start in starts]), \
             patch.object(activity, "bounded_read", return_value=raw) as reader, \
             patch.object(activity.os, "scandir", return_value=nullcontext(iter(entries))), \
             patch.object(activity.os, "readlink", side_effect=targets) as links:
            result = activity.read_child_process_session(2381581, 202.1, time.monotonic() + 1)
        reader.assert_called_once_with(Path("/proc/2381581/cmdline"), 16 * 1024)
        for call in links.call_args_list:
            self.assertEqual(call.args[0].parent, Path("/proc/2381581/fd"))
        return result, path, links.call_count

    def test_overwritten_pi_title_uses_only_exact_open_fd_target(self):
        path = str(Path("sessions/subagents/child.jsonl").resolve())
        result, _, count = self.read(b"pi\0", ["pipe:[123]", path])
        self.assertEqual(result, {"fd_paths": [path], "fd_complete": True})
        self.assertEqual(count, 2)

    def test_cmdline_conflict_is_retained_and_cannot_be_overridden_by_fd(self):
        path = str(Path("sessions/subagents/child.jsonl").resolve())
        result, _, _ = self.read(b"pi\0--session\0DIFFERENT-child-session\0", [path])
        self.assertFalse(activity.process_session_matches(result, {"session_id": "child-session", "session_path": path}))

    def test_pid_reuse_invalidates_read_and_fd_work_is_bounded(self):
        result, _, _ = self.read(b"pi\0--session=child-session\0", [], starts=(202.1, 300))
        self.assertIsNone(result)
        result, _, count = self.read(b"pi\0", ["pipe:[123]"] * 100)
        self.assertFalse(result["fd_complete"])
        self.assertEqual(count, 64)

    def test_truncated_argv_or_repeated_session_options_fail_closed(self):
        for raw in (b"pi\0--session\0child-session", b"pi\0--session\0one\0--session=two\0"):
            result, _, count = self.read(raw)
            self.assertIsNone(result)
            self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
