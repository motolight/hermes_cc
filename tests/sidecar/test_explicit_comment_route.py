"""One native reply comment retains its explicit, author-attested recipient."""
import unittest

import comms
import taskhistory
import team
from telemetry import utc


class ExplicitCommentRouteRegression(unittest.TestCase):
    bind = "[bind готово pb-20261201T014451Z-8f92cd] — приёмка пройдена."

    def projections(self, body, author="mercury"):
        event = comms.comment_events([{"task_id": "t_one", "author": author, "body": body,
                                      "created_at": 1000, "comment_id": 7}], "dept")[0]
        history = taskhistory._entry_from_comment(
            {"id": 7, "author": author, "body": body, "created_at": 1000},
            card="dept:t_one", assignee="mercury", card_open=False, now=1010)
        edges = team.graph_edges([{"id": "dept:t_one", "assignee": "mercury", "status": "done",
                                   "comments": [{"author": author, "body": body, "ts": utc(1000)}]}],
                                 [], epoch=1010, profiles=["mercury", "pulse", "pixel"])
        return event, history, [edge for edge in edges if edge["kind"] == "message"]

    def test_native_completed_comment_routes_the_same_single_event(self):
        for route in ("@mercury→@pulse", "@mercury -> @pulse"):
            with self.subTest(route=route):
                body = f"{self.bind}\n\n{route} ответ по приёмке HCC:\nРезультат принят."
                event, history, edges = self.projections(body)
                self.assertEqual((event["id"], event["kind"], event["from"], event["to"]),
                                 ("dept:t_one:c7", "result", "mercury", "pulse"))
                self.assertEqual((history["ref"], history["kind"], history["actor"], history["target"]),
                                 ("dept:t_one#c7", "result", "mercury", "pulse"))
                self.assertEqual(len(edges), 1)
                self.assertEqual((edges[0]["from"], edges[0]["to"]), ("profile:mercury", "profile:pulse"))

    def test_standalone_route_header_supports_normal_profile_labels(self):
        self.assertEqual(comms.comment_recipient("@worker.one -> @worker-two: ready", "worker.one"), "worker-two")
        self.assertEqual(comms.comment_recipient("\n@mercury→@pulse.\nReady", "mercury"), "pulse")

    def test_conflicting_invalid_self_or_quoted_routes_stay_unknown_everywhere(self):
        for body in (
            f"{self.bind}\n\n@pixel→@pulse ready",
            f"{self.bind}\n\n@Mercury→@pulse ready",
            f"{self.bind}\n\n@mercury→@mercury ready",
            f"{self.bind}\n\n@mercury→@pulse ready\n@mercury→@pixel ready",
            f"{self.bind}\n\n@mercury→@pulse→@pixel ready",
            f"{self.bind}\n\n@mercury→@pulse/invalid ready",
            f"{self.bind}\n\n@mercury→@{'x' * 65} ready",
            f"{self.bind}\n\n> @mercury→@pulse past reply",
            f"{self.bind}\n\n```text\n@mercury→@pulse past reply\n```",
            f"{self.bind}\n\n    @mercury→@pulse code example",
            f"{self.bind}\n\nРанее было записано:\n@mercury→@pulse past reply",
            "> @mercury→@pulse quoted",
        ):
            with self.subTest(body=body):
                event, history, edges = self.projections(body)
                self.assertIsNone(event["to"])
                self.assertIsNone(history["target"])
                self.assertEqual(edges, [])
        self.assertIsNone(comms.comment_recipient("@mercury→@pulse ready"))

    def test_plain_bind_never_infers_receiver_and_delegation_keeps_job_priority(self):
        for body in (f"{self.bind}\n\nзатем ответ @pulse.", f"{self.bind}\n\n@pulse will receive a reply"):
            event, history, edges = self.projections(body)
            self.assertIsNone(event["to"])
            self.assertIsNone(history["target"])
            self.assertEqual(edges, [])
        body = "[bind делегирован pb-20261201T014451Z-8f92cd]\n\n@mercury→@pulse ready"
        event, history, edges = self.projections(body)
        self.assertEqual(event["to"], "pi_job:pb-20261201T014451Z-8f92cd")
        self.assertEqual(history["target"], event["to"])
        self.assertEqual(edges, [])


if __name__ == "__main__":
    unittest.main()
