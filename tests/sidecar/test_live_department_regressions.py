"""Regression evidence for the live department contract, with no external services."""
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import activity
import comms
import kanban
import taskhistory
import team
import telemetry


class DepartmentRegressions(unittest.TestCase):
    def test_explicit_pi_card_wins_and_todo_is_not_current(self):
        tasks = [{"id": "a:old", "board": "a", "title": "Other", "assignee": "atlas", "status": "running"},
                 {"id": "b:new", "board": "b", "title": "Current", "assignee": "lead", "status": "blocked"}]
        job = {"job_id": "pb-one", "profile": "atlas", "board": "b", "task": "new", "open": True}
        self.assertEqual(team.current_task("atlas", tasks, [job])["id"], "b:new")
        self.assertIsNone(team.current_task("atlas", [{**tasks[0], "status": "todo"}], []))
        self.assertEqual(team.current_task("atlas", [], [job])["id"], "b:new")

    def test_counts_are_not_limited_by_snapshot_record_budget(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE tasks (status TEXT)")
            db.executemany("INSERT INTO tasks VALUES (?)", [("done",)] * 12000)
            self.assertEqual(kanban._board_counts(db), {"done": 12000})

    def test_gpu_host_is_probe_host_not_metrics_host_when_local(self):
        result = SimpleNamespace(stdout="0, NVIDIA RTX 3090, 10, 100, 24000, 50, 90\n")
        origin = SimpleNamespace(host="192.168.1.123")
        with patch.object(telemetry.subprocess, "run", return_value=result):
            self.assertEqual(telemetry.collect_gpu(origin, "hermes")[0][0]["host"], origin.host)
            self.assertEqual(telemetry.collect_gpu(origin)[0][0]["host"], "localhost")

    def test_activity_transition_time_is_stable_without_stale_state(self):
        tracker = activity.ActivityTracker()
        first = tracker.stamp("profile:atlas", {"state": "generating"}, 100)
        second = tracker.stamp("profile:atlas", {"state": "generating"}, 110)
        self.assertEqual(first["since_ts"], second["since_ts"])
        unknown = tracker.stamp("profile:atlas", {"state": "unknown"}, 120)
        self.assertEqual(unknown["state"], "unknown")
        self.assertNotEqual(second["since_ts"], unknown["since_ts"])
        self.assertIsNone(unknown["since_ts"])
        started = telemetry.utc(80)
        command = tracker.stamp("worker", {"state": "executing_command", "detail": "pytest", "since_ts": started}, 140)
        self.assertEqual(command["since_ts"], started)
        generating = tracker.stamp("worker", {"state": "generating", "since_ts": started}, 150)
        self.assertEqual(generating["since_ts"], telemetry.utc(150))
        tracker.stamp("worker", {"state": "executing_command", "detail": "pytest", "since_ts": started}, 160)
        restarted = tracker.stamp("worker", {"state": "executing_command", "detail": "pytest", "since_ts": telemetry.utc(165)}, 170)
        self.assertEqual(restarted["since_ts"], telemetry.utc(165))

    def test_employee_command_never_exposes_arbitrary_arguments(self):
        self.assertEqual(team.safe_command("python3 /home/hermes/worker.py --prompt 'private request' --token hunter2"), "python3 worker.py")
        self.assertEqual(team.safe_command("bash -lc 'echo private-request'"), "bash")
        self.assertEqual(team.safe_command("git status --porcelain"), "git status")
        self.assertIsNone(team.safe_command(None))

    def test_open_job_keeps_parent_waiting_when_job_activity_is_unknown(self):
        result = activity.classify_node(tree={}, root_pids=[], delegated=[{
            "job_id": "pb-one", "activity": {"state": "unknown"}}], fresh_s=15, stall_s=900, now=1000)
        self.assertEqual(result["state"], "waiting_subagent")
        self.assertEqual(result["nested"][0]["state"], "unknown")

    def test_wake_requires_real_delivery_timestamp_and_freshest_message_wins(self):
        now = 1800000000
        job = {"job_id": "pb-one", "profile": "atlas", "open": False, "wake_delivered": True,
               "updated_at": telemetry.utc(now - 1)}
        edges = team.graph_edges([], [job], epoch=now)
        self.assertFalse(next(edge for edge in edges if edge["kind"] == "wake")["active"])
        job["wake_at"] = telemetry.utc(now - 10)
        edges = team.graph_edges([], [job], epoch=now)
        self.assertTrue(next(edge for edge in edges if edge["kind"] == "wake")["active"])
        card = {"id": "b:t", "comments": [{"author": "lead", "body": "@atlas hi", "ts": telemetry.utc(now - 60)}]}
        event = {"kind": "message_agent", "from": "lead", "to": "atlas", "at": telemetry.utc(now - 5)}
        messages = [edge for edge in team.graph_edges([card], [], [event], epoch=now) if edge["kind"] == "message"]
        self.assertEqual(len(messages), 1)
        self.assertTrue(messages[0]["active"])

    def test_long_text_cap_is_explicit_and_secrets_stay_filtered(self):
        result = taskhistory.entry(telemetry.utc(1000), "comment", text="z" * 20000,
                                   source="kanban", active=False, ref="e1")
        self.assertTrue(result["text_truncated"])
        self.assertLessEqual(len(result["text"]), taskhistory.TEXT_LIMIT + 1)
        secret = taskhistory.entry(telemetry.utc(1000), "comment", text="password=reallyprivate",
                                   source="kanban", active=False, ref="e1")
        self.assertNotIn("reallyprivate", secret["text"])

    def test_communications_name_real_job_and_subagent_endpoints(self):
        now = 1800000000
        job = {"job_id": "pb-one", "profile": "atlas", "board": "dept", "task": "t_one",
               "created_at": telemetry.utc(now - 30), "open": True}
        node = {"id": "subagent:abc", "kind": "subagent", "parent": "pi_job:pb-one", "jobId": "pb-one",
                "startedAt": telemetry.utc(now - 10), "active": True}
        events = comms.team_communications([], [job], [node], now)
        self.assertEqual(events[0]["from_id"], "pi_job:pb-one")
        self.assertEqual(events[0]["to_id"], "subagent:abc")
        self.assertEqual(events[1]["from_id"], "profile:atlas")
        self.assertTrue(all(event["task"] == "dept:t_one" for event in events))

    def test_structured_delegation_outranks_future_reply_mention(self):
        text = "[bind делегирован pb-20261201T011530Z-b9bbd1] затем ответ @pulse."
        self.assertEqual(comms.comment_recipient(text), "pi_job:pb-20261201T011530Z-b9bbd1")
        self.assertEqual(comms.comment_recipient("@mercury. проверь"), "mercury")
        self.assertIsNone(comms.comment_recipient("готова проверка"))
        entry = taskhistory._entry_from_comment({"id": 1, "created_at": 1000, "author": "mercury", "body": text},
                    card="b:t", assignee="mercury", card_open=True, now=1010)
        self.assertEqual(entry["target"], "pi_job:pb-20261201T011530Z-b9bbd1")
        edges = team.graph_edges([{"id": "b:t", "assignee": "mercury", "comments": [
            {"author": "mercury", "body": text, "ts": telemetry.utc(1000)}]}], [], epoch=1010)
        self.assertFalse(any(edge["to"] == "profile:pulse" for edge in edges))

    def test_native_parent_and_subagent_events_keep_distinct_identity(self):
        job = {"job_id": "pb-one", "profile": "atlas", "board": "b", "task": "t"}
        events = [{"id": "native:task", "job_id": "pb-one", "kind": "delegation", "executor_kind": "pi", "body": "parent request"},
                  {"id": "child:task", "job_id": "pb-one", "kind": "delegation", "executor_kind": "subagent", "executor_id": "subagent:a", "body": "child request"},
                  {"id": "child:result", "job_id": "pb-one", "kind": "result", "executor_kind": "subagent", "executor_id": "subagent:a", "to": "pi:raw"}]
        comms.correlate_pi_events(events, [job])
        self.assertEqual(len({event["id"] for event in events}), 3)
        self.assertEqual(events[0]["id"], "delegate:pb-one")
        self.assertEqual(events[1]["id"], "subagent:a:started")
        self.assertEqual((events[1]["from_id"], events[1]["to_id"]), ("pi_job:pb-one", "subagent:a"))
        self.assertEqual((events[2]["from_id"], events[2]["to_id"]), ("subagent:a", "pi_job:pb-one"))
        self.assertEqual(events[1]["body"], "child request")

    def test_history_reads_actual_subagent_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            path = project / "session_s-one.jsonl"
            records = [{"type": "session", "id": "s-one"},
                       {"type": "message", "timestamp": 20, "message": {"role": "assistant", "content": [
                           {"type": "toolCall", "name": "subagent", "id": "call-one", "arguments": {"agent": "writer", "task": "verify output"}}]}},
                       {"type": "message", "timestamp": 30, "message": {"role": "toolResult", "toolName": "subagent", "toolCallId": "call-one",
                           "details": {"output": "verified output", "exitCode": 0}}}]
            path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            job = {"job_id": "pb-one", "status": "completed", "created_at": 10, "updated_at": 100,
                   "pi_session_id": "s-one", "pi_session_file": str(path), "task": "[kanban:b/t]", "origin": {"profile": "atlas"}}
            entries, limits = taskhistory.subagent_history([job], root, 120, time.monotonic() + 5)
            self.assertEqual(limits, [])
            self.assertEqual([row["kind"] for row in entries], ["delegate", "result"])
            self.assertEqual(entries[0]["actor"], "pi_job:pb-one")
            self.assertEqual(entries[1]["target"], "pi_job:pb-one")
            self.assertEqual(entries[1]["text"], "verified output")

    def test_recorded_result_and_feedback_do_not_invent_participants(self):
        job = {"job_id": "pb-one", "status": "completed", "finished_at": 100,
               "origin": {"profile": "atlas"}, "final_result": "Result recorded",
               "feedbacks": [{"at": 90, "text": "Please revise", "origin": {"profile": "pixel"}}]}
        entries = taskhistory._job_entries(job, now=120)
        self.assertIsNone(next(row for row in entries if row["kind"] == "result")["target"])
        self.assertEqual(next(row for row in entries if row["kind"] == "rework")["actor"], "pixel")

    def test_history_pages_cover_equal_timestamp_comments_once_and_keep_long_text(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            with closing(sqlite3.connect(home / "kanban.db")) as db:
                db.execute("CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, status TEXT)")
                db.execute("INSERT INTO tasks VALUES ('t_one','Task','atlas','running')")
                db.execute("CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT, created_at REAL)")
                db.executemany("INSERT INTO task_comments VALUES (?, 't_one', 'lead', ?, 1800000000.1234562)",
                               [(i, f"@atlas comment {i}\n" + "detail " * 100) for i in range(1, 551)])
                db.commit()
            seen, cursor, pages = [], None, 0
            while True:
                payload, reason = taskhistory.task_history(home, None, "default", "t_one", 1800001000,
                                                          time.monotonic() + 10, cursor=cursor)
                self.assertEqual(reason, "ok")
                self.assertTrue(all(len(item["text"]) > 400 and not item["active"] for item in payload["entries"]))
                self.assertTrue(all(item["actor"] == "lead" and item["target"] == "atlas" for item in payload["entries"]))
                seen.extend(item["ref"] for item in payload["entries"])
                cursor, pages = payload["next_cursor"], pages + 1
                if cursor is None:
                    break
                self.assertLess(pages, 10)
            self.assertEqual(len(seen), 550)
            self.assertEqual(len(set(seen)), 550)

    def test_board_filter_does_not_expose_other_board_current_task(self):
        snapshot = {"agents": [{"id": "profile:atlas", "kind": "profile", "profile": "atlas",
                               "current_task": {"board": "secret", "id": "secret:t"}, "task": {"board": "secret"}},
                              {"id": "pi_job:pb", "kind": "pi_job", "jobId": "pb", "profile": "atlas"}],
                    "pi_jobs": [{"job_id": "pb", "board": "secret", "profile": "atlas"}], "tasks": [], "edges": []}
        filtered = team.apply_filters(snapshot, board="public", profile="atlas")
        self.assertEqual(filtered["pi_jobs"], [])
        self.assertEqual(len(filtered["agents"]), 1)
        self.assertIsNone(filtered["agents"][0]["current_task"])
        self.assertEqual(snapshot["agents"][0]["current_task"]["board"], "secret")


if __name__ == "__main__":
    unittest.main()
