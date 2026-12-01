"""Queue admission cannot be reported as Pi execution time."""
import copy
import unittest

import taskhistory
import team
from telemetry import utc


class JobQueueTimingRegression(unittest.TestCase):
    def document(self):
        return {"job_id": "pb-one", "status": "completed", "created_at": 1000,
                "origin": {"profile": "mercury"},
                "queue": {"queued_at": 1000, "started_at": 5603},
                "last_run": {"started_at": 5603},
                "turns": [{"started_at": 1000, "finished_at": 5722}]}

    def test_native_queued_turn_start_is_not_execution_start(self):
        doc = self.document()
        job = team.parse_job("pb-one", doc, 6000)
        self.assertEqual(job["started_at"], utc(5603))
        self.assertEqual(job["finished_at"], utc(5722))
        self.assertEqual(job["durations"], {"queue": 4603, "wait": 4603, "run": 119})
        starts = [row for row in taskhistory._job_entries(doc, now=6000) if row["text"] == "job started"]
        self.assertEqual([row["at"] for row in starts], [utc(5603)])

    def test_last_run_is_an_explicit_launch_when_queue_start_is_absent(self):
        doc = self.document()
        del doc["queue"]["started_at"]
        job = team.parse_job("pb-one", doc, 6000)
        self.assertEqual(job["durations"], {"queue": 4603, "wait": 4603, "run": 119})
        self.assertEqual(job["started_at"], utc(5603))

    def test_pending_queue_accrues_wait_without_claiming_execution(self):
        doc = self.document()
        doc.update(status="queued", last_run={}, queue={"queued_at": 1000}, turns=[{"started_at": 1000}])
        for now in (1100, 1200):
            job = team.parse_job("pb-one", doc, now)
            self.assertIsNone(job["started_at"])
            self.assertEqual(job["durations"], {"queue": now - 1000, "wait": now - 1000, "run": None})
            self.assertFalse(any(row["text"] == "job started" for row in taskhistory._job_entries(doc, now=now)))

    def test_missing_execution_evidence_and_reversed_bounds_are_not_guessed(self):
        variants = [
            {"status": "running", "created_at": 1000},
            {"status": "completed", "created_at": 1000, "finished_at": 1200},
            {"status": "completed", "created_at": 1000, "started_at": 1200, "finished_at": 1100},
            {"status": "running", "created_at": 1000, "queue": {"queued_at": 1000},
             "turns": [{"started_at": 1000}]},
        ]
        for doc in variants:
            with self.subTest(doc=doc):
                job = team.parse_job("pb-one", doc, 1500)
                self.assertIsNone(job["durations"]["run"])
                self.assertIsNone(job["started_at"])

    def test_rework_launch_does_not_replace_first_completed_run_boundary(self):
        doc = {"job_id": "pb-one", "status": "completed", "created_at": 1000,
               "started_at": 1010, "queue": {"queued_at": 1500, "started_at": 1550},
               "last_run": {"started_at": 1550},
               "turns": [{"started_at": 1010, "finished_at": 1100},
                         {"started_at": 1500, "finished_at": 1600}]}
        for top_level_start in (True, False):
            variant = copy.deepcopy(doc)
            if not top_level_start:
                del variant["started_at"]
            job = team.parse_job("pb-one", variant, 1700)
            self.assertEqual(job["started_at"], utc(1010))
            self.assertEqual(job["durations"], {"queue": 50, "wait": 10, "run": 590})
            starts = [row for row in taskhistory._job_entries(variant, now=1700) if row["text"] == "job started"]
            self.assertEqual([row["at"] for row in starts], [utc(1010)])
        doc.update(status="queued", queue={"queued_at": 1500}, turns=[doc["turns"][0], {"started_at": 1500}])
        job = team.parse_job("pb-one", doc, 1520)
        self.assertEqual(job["durations"], {"queue": 20, "wait": 10, "run": 90})


if __name__ == "__main__":
    unittest.main()
