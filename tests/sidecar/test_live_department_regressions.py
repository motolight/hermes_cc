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

    def test_history_pages_cover_equal_timestamp_comments_once_and_keep_long_text(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            with closing(sqlite3.connect(home / "kanban.db")) as db:
                db.execute("CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, status TEXT)")
                db.execute("INSERT INTO tasks VALUES ('t_one','Task','atlas','running')")
                db.execute("CREATE TABLE task_comments (id INTEGER PRIMARY KEY, task_id TEXT, author TEXT, body TEXT, created_at REAL)")
                db.executemany("INSERT INTO task_comments VALUES (?, 't_one', 'lead', ?, 1000)",
                               [(i, f"@atlas comment {i}\n" + "detail " * 100) for i in range(1, 551)])
                db.commit()
            seen, cursor, pages = [], None, 0
            while True:
                payload, reason = taskhistory.task_history(home, None, "default", "t_one", 1100,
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
