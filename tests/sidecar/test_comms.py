import time

from conftest import iso, make_board, write_job

import comms


def collect(home, jobs, now=None, deadline_offset=5):
    return comms.collect_comms(home, jobs, now or time.time(), time.monotonic() + deadline_offset)


def test_comment_kinds_mentions_and_thread_identity(tmp_path):
    now = int(time.time())
    make_board(
        tmp_path / "hermes" / "kanban" / "boards", "dept-x",
        tasks=[("t_run", "Run me", "atlas", "running", now - 900, now - 900, now - 100, None)],
        comments=[("t_run", "lead", "plain note for @pixel", now - 500),
                  ("t_run", "lead", "[bind делегирован pb-1]", now - 400),
                  ("t_run", "atlas", "[bind готово pb-1]", now - 300),
                  ("t_run", "lead", "[bind возврат pb-1]", now - 200),
                  ("t_run", "bridge", "[bind wake pb-1]", now - 100)],
    )
    events, entry = collect(tmp_path / "hermes", None)
    assert entry["id"] == "comms" and entry["status"] == "available"
    assert [event["kind"] for event in events] == ["wake", "feedback", "result", "delegation", "message"]
    assert all(event["channel"] == "communication" for event in events)
    assert [event["at"] for event in events] == sorted([event["at"] for event in events], reverse=True)
    wake = events[0]
    assert wake["from"] == "bridge" and wake["to"] == "atlas" and wake["profile"] == "bridge"
    assert wake["title"] == "Wake signal" and wake["source"] == "kanban"
    assert wake["task"] == wake["thread"] == "dept-x:t_run"
    assert wake["id"] == "dept-x:t_run:c5" and wake["board"] == "dept-x"
    assert events[-1]["to"] == "pixel"                      # @mention wins over the assignee
    assert events[-1]["body"] == "plain note for @pixel"
    assert all(event["body"] is not None for event in events)


def test_comment_bodies_never_publish_secrets_or_multiline_text(tmp_path):
    now = int(time.time())
    make_board(
        tmp_path / "hermes" / "kanban" / "boards", "dept-x",
        tasks=[("t1", "Solo", "atlas", "running", now - 900, now - 900, now - 100, None)],
        comments=[("t1", "lead", "sk-abcdefgh12345678", now - 400),
                  ("t1", "lead", "token is sk-abcdefgh12345678 here", now - 300),
                  ("t1", "lead", "line one\nline two", now - 200),
                  ("t1", "lead", "y" * 5000, now - 100)],
    )
    events, entry = collect(tmp_path / "hermes", None)
    by_id = {event["id"]: event for event in events}
    assert by_id["dept-x:t1:c1"]["body"] is None            # nothing but a credential
    assert by_id["dept-x:t1:c2"]["body"] == "token is [redacted] here"
    assert by_id["dept-x:t1:c3"]["body"] == "line one line two"
    long_body = by_id["dept-x:t1:c4"]["body"]
    assert len(long_body) <= comms.COMMENT_BODY_LIMIT + 1    # the ellipsis is one extra character
    assert long_body.endswith("…")
    assert entry["status"] == "available"


def test_bridge_wakes_are_events_toward_the_origin_profile(tmp_path):
    now = int(time.time())
    bridge = tmp_path / "bridge"
    write_job(bridge, "pb-one", {"job_id": "pb-one", "status": "completed",
                               "origin": {"profile": "atlas"},
                               "delivery": {"at": iso(now - 60)},
                               "task": "continue [kanban:dept-x/t_run]",
                               "wake": {"routed": True, "delivered": True, "attempts": 1}}, now - 60)
    write_job(bridge, "pb-quiet", {"job_id": "pb-quiet", "status": "running",
                                 "origin": {"profile": "pixel"}, "wake": {"routed": False, "delivered": False}},
              now - 30)
    write_job(bridge, "pb-late", {"job_id": "pb-late", "status": "failed",
                                "origin": {"profile": None}, "finished_at": now - 20,
                                "task": "no card here", "wake": {"delivered": True}}, now - 20)
    events, entry = collect(tmp_path / "hermes", bridge / "jobs")
    assert entry["status"] == "available"
    assert [event["id"] for event in events] == ["wake:pb-late", "wake:pb-one"]
    routed, = [event for event in events if event["id"] == "wake:pb-one"]
    assert routed["at"] == iso(now - 60)
    assert routed["from"] == "pi" and routed["to"] == "atlas" and routed["profile"] == "atlas"
    assert routed["board"] == "dept-x" and routed["task"] == "dept-x:t_run"
    assert routed["body"] == "Pi job pb-one wake atlas (completed)"
    orphan, = [event for event in events if event["id"] == "wake:pb-late"]
    assert orphan["at"] == iso(now - 20) and orphan["to"] is None and orphan["profile"] is None
    assert orphan["board"] is None and orphan["task"] is None


def test_only_the_recent_window_and_the_newest_events_survive(tmp_path):
    now = int(time.time())
    total = comms.MAX_COMMS_EVENTS + 10
    make_board(
        tmp_path / "hermes" / "kanban" / "boards", "dept-x",
        tasks=[("t1", "Solo", "atlas", "running", now - 9 * 86400, now, now, None)],
        comments=[("t1", "lead", f"note {index}", now - index * 60) for index in range(1, total)]
                 + [("t1", "lead", "ancient note", now - 8 * 86400)],
    )
    events, entry = collect(tmp_path / "hermes", None)
    assert len(events) == comms.MAX_COMMS_EVENTS
    assert [event["body"] for event in events][:2] == ["note 1", "note 2"]   # newest first
    assert "ancient note" not in {event["body"] for event in events}
    assert entry["status"] == "partial"
    assert entry["limits"]


def test_unreadable_sources_report_unavailable_without_events(tmp_path):
    events, entry = collect(tmp_path / "hermes", tmp_path / "bridge")
    assert events == [] and entry["status"] == "unavailable"
    assert entry["limits"]
