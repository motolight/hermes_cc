import time

from conftest import iso, make_board

import kanban


def test_task_list_gains_comments_rework_and_last_event(tmp_path):
    now = int(time.time())
    old = now - 5000
    make_board(
        tmp_path / "hermes" / "kanban" / "boards", "dept-x",
        tasks=[("t_run", "Run me", "atlas", "running", old, old, now - 100, None),
               ("t_done", "Done", "atlas", "done", old, old, now - 200, now - 200)],
        comments=[("t_run", "lead", "[bind atlas pid 7]", now - 300),
                  ("t_run", "atlas", "second note " + "x" * 400, now - 200),
                  ("t_run", "lead", "dropped oldest note", now - 4000),
                  ("t_done", "atlas", "closing note", now - 210)],
        events=[("t_run", "created", old), ("t_run", "claimed", old + 1),
                ("t_run", "claimed", old + 2), ("t_run", "heartbeat", now - 100),
                ("t_done", "created", old), ("t_done", "completed", now - 200)],
    )
    tasks, boards, entry = kanban.collect_kanban(tmp_path / "hermes", time.monotonic() + 5)
    by_id = {task["id"]: task for task in tasks}
    run = by_id["dept-x:t_run"]
    assert run["board"] == "dept-x"
    assert run["returned_for_rework"] is True          # two claimed events
    assert run["lastEventAt"] == iso(now - 100)
    assert len(run["comments"]) == 2                    # newest bounded, oldest first
    assert [c["author"] for c in run["comments"]] == ["lead", "atlas"]
    assert run["comments"][0]["body"] == "[bind atlas pid 7]"
    assert run["comments"][0]["ts"] == iso(now - 300)
    assert len(run["comments"][1]["body"]) <= 160
    done = by_id["dept-x:t_done"]
    assert done["returned_for_rework"] is False
    assert done["comments"] == [{"ts": iso(now - 210), "author": "atlas", "body": "closing note"}]
    assert entry["id"] == "kanban"
    assert boards == [{"slug": "dept-x", "name": "dept-x", "archived": False,
                       "counts": {"running": 1, "done": 1}, "total": 2, "open": 1}]


def test_task_list_survives_missing_optional_tables(tmp_path):
    import sqlite3
    board = tmp_path / "hermes" / "kanban" / "boards" / "dept-y"
    board.mkdir(parents=True)
    with sqlite3.connect(board / "kanban.db") as db:
        db.executescript("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, assignee TEXT,"
                         " status TEXT, created_at REAL, started_at REAL, updated_at REAL);"
                         "INSERT INTO tasks VALUES ('t1', 'Solo', 'atlas', 'todo', 1, 1, 1);")
    tasks, boards, entry = kanban.collect_kanban(tmp_path / "hermes", time.monotonic() + 5)
    task = tasks[0]
    assert task["id"] == "dept-y:t1"
    assert task["comments"] == [] and task["returned_for_rework"] is False
    assert boards[0]["counts"] == {"todo": 1}


def test_board_counters_stay_exact_when_cards_leave_the_window(tmp_path):
    hidden = kanban.MAX_TASKS_PER_BOARD + kanban.MAX_TASKS + 20
    cards = [(f"t{index:04d}", f"Card {index}", "atlas", "done" if index % 2 == 0 else "todo",
              1000 + index, 1000, 2000 + index, None) for index in range(hidden)]
    make_board(tmp_path / "hermes" / "kanban" / "boards", "wide", cards)
    tasks, boards, entry = kanban.collect_kanban(tmp_path / "hermes", time.monotonic() + 5)
    assert len(tasks) == kanban.MAX_TASKS_PER_BOARD
    assert entry["status"] == "partial"
    board, = boards
    assert board["slug"] == "wide" and board["archived"] is False
    assert board["counts"] == {"done": hidden // 2, "todo": hidden // 2}
    assert board["total"] == hidden and board["open"] == hidden // 2


def test_archived_board_keeps_counters_but_sheds_its_cards(tmp_path):
    directory = tmp_path / "hermes" / "kanban" / "boards"
    archived = make_board(directory, "old", [("t1", "Old card", "atlas", "done", 1, 1, 1, 1)])
    (archived.parent / "board.json").write_text('{"archived": true, "name": "Old board"}', encoding="utf-8")
    active = make_board(directory, "live", [("t2", "Live card", "atlas", "ready", 2, 2, 2, None)])
    (active.parent / "board.json").write_text('{"name": "\u0416\u0438\u0432\u0430\u044f \u0434\u043e\u0441\u043a\u0430"}', encoding="utf-8")
    tasks, boards, entry = kanban.collect_kanban(tmp_path / "hermes", time.monotonic() + 5)
    assert [task["board"] for task in tasks] == ["live"]
    assert entry["status"] == "available"
    assert [(board["slug"], board["name"], board["archived"], board["open"]) for board in boards] == [
        ("live", "\u0416\u0438\u0432\u0430\u044f \u0434\u043e\u0441\u043a\u0430", False, 1),
        ("old", "Old board", True, 0),
    ]
    assert boards[1]["counts"] == {"done": 1} and boards[1]["total"] == 1
