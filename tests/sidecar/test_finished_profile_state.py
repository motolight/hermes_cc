"""A freshly written completion log must not keep an idle profile working."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import team


class FinishedProfileStateRegression(unittest.TestCase):
    def test_completed_cards_and_recent_log_are_idle_but_live_work_survives(self):
        now = 1800000000
        config = SimpleNamespace(hermes_home=Path("unused"), pi_bridge_home=None,
                                 pi_jobs_limit=48, stall_worker_s=900, stall_card_s=1800)
        roster = [{"name": name, "lead": name == "default", "role": "Employee", "reasoning": None}
                  for name in ("default", "pulse", "mercury", "atlas", "live")]
        tasks = [
            {"id": "dept-demo:pulse-1", "board": "dept-demo", "assignee": "pulse", "status": "done"},
            {"id": "dept-demo:pulse-2", "board": "dept-demo", "assignee": "pulse", "status": "done"},
            {"id": "dept-demo:mercury", "board": "dept-demo", "assignee": "mercury", "status": "blocked"},
            {"id": "dept-demo:atlas", "board": "dept-demo", "assignee": "atlas", "status": "running"},
        ]
        jobs = [{"job_id": "pb-queued", "profile": "mercury", "status": "queued", "open": True,
                 "board": "dept-demo", "task": "mercury"},
                {"job_id": "pb-finished", "profile": "pulse", "status": "completed", "open": False,
                 "board": "dept-demo", "task": "pulse-2"}]
        agents = [{"id": "executor:live", "kind": "executor", "runKind": "worker", "role": "Hermes",
                   "profile": "live", "status": "running", "active": True},
                  {"id": "executor:old", "kind": "executor", "runKind": "worker", "role": "Hermes",
                   "profile": "pulse", "status": "running", "active": False}]
        with patch.object(team, "cached_roster", return_value=roster), \
             patch.object(team, "profile_tokens", return_value={"in": 0, "out": 0, "total": 0, "updated_ts": None}), \
             patch.object(team, "agent_log_age", return_value=3), \
             patch.object(team, "collect_pi_jobs", return_value=jobs):
            team.collect_team(config, tasks, agents, [], [], [], now)
        profiles = {node["profile"]: node for node in agents if node["kind"] == "profile"}
        self.assertEqual(profiles["pulse"]["state"], "idle")
        self.assertIsNone(profiles["pulse"]["current_task"])
        self.assertEqual(profiles["mercury"]["state"], "waiting_pi")
        self.assertEqual(profiles["mercury"]["current_task"]["id"], "dept-demo:mercury")
        self.assertEqual(profiles["atlas"]["state"], "working")
        self.assertEqual(profiles["live"]["state"], "working")

    def test_activity_sync_preserves_attested_live_work_without_promoting_log_recency(self):
        nodes = [{"id": "profile:" + state, "kind": "profile", "state": "idle", "activity": {"state": state}}
                 for state in ("generating", "executing_command", "processing_context", "unknown")]
        team.sync_activity(nodes, [], 1800000000)
        self.assertEqual([node["state"] for node in nodes], ["working", "working", "idle", "idle"])

    def test_verified_session_precedence_and_pi_are_preserved(self):
        self.assertEqual(team.derive_state(has_active_session=True, has_open_pi_job=True, log_age_s=None), "working")
        self.assertTrue(team.active_hermes_executor({"kind": "hermes", "status": "streaming"}))
        self.assertFalse(team.active_hermes_executor({"kind": "executor", "active": True, "status": "queued", "role": "Pi Bridge"}))
        self.assertEqual(team.derive_state(log_age_s=3, has_blocked_card=True), "blocked")
        self.assertEqual(team.derive_state(log_age_s=None), "unknown")


if __name__ == "__main__":
    unittest.main()
