"""Selected boards stay browsable when their cards leave the global snapshot window."""
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import kanban
import server


class BoardDetailRegression(unittest.TestCase):
    def test_selected_board_outside_snapshot_auth_limits_and_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home = root / "hermes"

            def board(slug, count, updated):
                path = home / "kanban" / "boards" / slug
                path.mkdir(parents=True)
                with closing(sqlite3.connect(path / "kanban.db")) as db:
                    db.execute("CREATE TABLE tasks (id TEXT, title TEXT, status TEXT, updated_at REAL)")
                    db.executemany("INSERT INTO tasks VALUES (?, ?, 'done', ?)",
                                   [(f"t_{index}", f"Card {index}", updated) for index in range(count)])
                    db.commit()
                return path

            board("a-new", 100, 2000)
            board("b-new", 101, 2000)
            capyhub = board("capyhub", 16, 1000)
            (capyhub / "board.json").write_text(json.dumps({"name": "Capyhub"}), encoding="utf-8")
            tasks, boards, _ = kanban.collect_kanban(home, time.monotonic() + 10)
            self.assertFalse(any(task["board"] == "capyhub" for task in tasks))
            self.assertEqual(next(row for row in boards if row["slug"] == "capyhub")["total"], 16)
            token_file = root / "token"
            token_file.write_text("board-test-token", encoding="utf-8")
            config = server.Config(token_file, home, root / "webui", None, "user")

            def fetch(query, token="board-test-token"):
                handler = server.Handler.__new__(server.Handler)
                handler.path = "/kanban/board" + query
                handler.server = SimpleNamespace(config=config)
                handler.headers = Message()
                if token is not None:
                    handler.headers[server.AUTH_HEADER] = token
                response = []
                handler.reply = lambda status, body: response.append((status, json.loads(body)))
                handler.do_GET()
                return response[0]

            with self.subTest("authenticated board request contract"):
                self.assertEqual(fetch("?slug=capyhub", token=None)[0], 401)
                self.assertEqual(fetch("?slug=capyhub", token="wrong")[0], 401)
                status, result = fetch("?slug=capyhub")
                self.assertEqual(status, 200)
                self.assertEqual((result["slug"], result["name"], result["total"], result["count"]), ("capyhub", "Capyhub", 16, 16))
                self.assertEqual(result["counts"], {"done": 16})
                self.assertFalse(result["truncated"])
                self.assertTrue(all(task["id"].startswith("capyhub:") for task in result["tasks"]))
                status, capped = fetch("?slug=b-new")
                self.assertEqual((status, capped["total"], capped["count"]), (200, 101, 100))
                self.assertTrue(capped["truncated"] and capped["limits"])
                for query in ("", "?slug=", "?slug=../etc", "?slug=capyhub&slug=a-new", "?slug=capyhub&extra=1", "?other=capyhub"):
                    self.assertEqual(fetch(query)[0], 400, query)
                self.assertEqual(fetch("?slug=unknown")[0], 404)
                self.assertEqual(fetch("?slug=default")[0], 503)  # Missing DB never becomes a complete empty board.
                with patch.object(server, "DB_TIME_LIMIT", -1):
                    status, payload = fetch("?slug=capyhub")
                    self.assertEqual((status, payload["reason"]), (503, "read_timeout"))
                with patch.object(kanban, "_read_board", side_effect=sqlite3.OperationalError("interrupted")):
                    status, payload = fetch("?slug=capyhub")
                    self.assertEqual((status, payload["total"], payload["status"]), (200, 16, "partial"))
                    self.assertTrue(payload["truncated"] and payload["limits"])
                (capyhub / "board.json").write_text(json.dumps({"name": "Capyhub", "archived": True}), encoding="utf-8")
                status, payload = fetch("?slug=capyhub")
                self.assertEqual((status, payload["total"], payload["tasks"]), (200, 16, []))
                self.assertTrue(payload["archived"] and payload["truncated"])


if __name__ == "__main__":
    unittest.main()
