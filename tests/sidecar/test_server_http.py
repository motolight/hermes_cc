import json
import threading
import time
import urllib.error
import urllib.request

from conftest import write_config, write_soul, write_token_db, make_board, write_job

import server
from activity import ACTIVITY_STATES


TOKEN = "test-token-123"


def build_home(tmp_path, now):
    home = tmp_path / "hermes"
    write_config(home / "config.yaml", effort="xhigh")
    write_soul(home / "profiles" / "atlas" / "SOUL.md", "atlas")
    write_config(home / "profiles" / "atlas" / "config.yaml", effort="high")
    write_token_db(home / "profiles" / "atlas" / "state.db",
                   [("s1", now - 3600, now - 60, 700, 173)])
    log = home / "profiles" / "atlas" / "logs" / "agent.log"
    log.parent.mkdir(parents=True)
    log.write_text("", encoding="utf-8")
    boards = home / "kanban" / "boards"
    make_board(boards, "dept-x",
               tasks=[("t_run", "Run", "atlas", "running", now - 500, now - 500, now - 60, None, "default"),
                      ("t_hold", "Hold", "atlas", "blocked", now - 500, None, now - 60, None)],
               comments=[("t_run", "default", "[bind atlas]", now - 400)],
               events=[("t_run", "created", now - 500), ("t_run", "claimed", now - 300)])
    make_board(boards, "dept-y",
               tasks=[("t_other", "Other", "bob", "running", now - 500, now - 500, now - 60, None)])
    bridge = tmp_path / "pi-bridge"
    write_job(bridge, "pb-1", {"job_id": "pb-1", "status": "running", "created_at": now - 200,
                               "updated_at": now - 20, "task": "do [kanban:dept-x/t_run]",
                               "pi_thinking": "high", "origin": {"profile": "atlas"},
                               "queue": {}, "wake": {"routed": "gateway:telegram"},
                               "delivery": {"attempted": True}, "watchdog": {},
                               "final_result": "saved /tmp/out/report.txt"}, now - 20)
    return home, bridge


def fetch(url, token=TOKEN):
    request = urllib.request.Request(url)
    if token is not None:
        request.add_header("X-Hermes-Sidecar-Token", token)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def start_server(tmp_path):
    now = int(time.time())
    home, bridge = build_home(tmp_path, now)
    token_file = tmp_path / "sidecar.token"
    token_file.write_text(TOKEN, encoding="utf-8")
    config = server.Config(token_file, home, tmp_path / "webui-state", None, "user", None, None,
                           bridge, tmp_path / "pi-sessions", None)
    instance = server.Server(("127.0.0.1", 0), config)
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    return instance, f"http://127.0.0.1:{instance.server_address[1]}"


def test_routes_and_snapshot_v2(tmp_path):
    instance, base = start_server(tmp_path)
    try:
        status, body = fetch(base + "/health", token=None)
        assert status == 200 and json.loads(body)["status"] == "ok"

        assert fetch(base + "/snapshot", token=None)[0] == 401
        assert fetch(base + "/snapshot", token="wrong")[0] == 401
        status, body = fetch(base + "/snapshot")
        assert status == 200
        data = json.loads(body)
        for key in ("agents", "runs", "issues", "links", "events", "tasks", "usage", "gpus",
                    "services", "metrics", "sources", "at"):
            assert key in data, key
        for key in ("pi_jobs", "edges", "stalls", "employees"):
            assert key in data, key
        assert "atlas" in data["employees"] and "default" in data["employees"]
        atlas = next(node for node in data["agents"]
                     if node.get("kind") == "profile" and node.get("profile") == "atlas")
        assert atlas["state"] in ("working", "idle", "waiting_pi", "blocked", "stalled", "unknown")
        assert atlas["reasoning"] == "high"
        assert atlas["tokens"]["total"] >= 873
        task = next(task for task in data["tasks"] if task["id"] == "dept-x:t_run")
        assert {"comments", "returned_for_rework", "pi_jobs", "artifacts", "board"} <= set(task)
        assert task["pi_jobs"] == ["pb-1"] and task["artifacts"] == ["/tmp/out/report.txt"]
        job = next(job for job in data["pi_jobs"] if job["job_id"] == "pb-1")
        assert job["profile"] == "atlas" and job["board"] == "dept-x" and job["wake_routed"] == "gateway:telegram"
        assert task["createdBy"] == "default"
        # A person is an endpoint by the id of the node that draws them.
        assert any(edge["type"] == "delegate" and edge["from"] == "profile:default"
                   for edge in data["edges"])
        assert not any(edge["type"] == "delegate" and edge["from"] == "atlas" for edge in data["edges"])

        # Filters (AND semantics, server-side).
        status, body = fetch(base + "/snapshot?board=dept-x")
        tasks = json.loads(body)["tasks"]
        assert tasks and all(task["board"] == "dept-x" for task in tasks)
        status, body = fetch(base + "/snapshot?profile=atlas")
        data = json.loads(body)
        assert data["tasks"] and all(task["assignee"] == "atlas" for task in data["tasks"])
        assert all(job["profile"] == "atlas" for job in data["pi_jobs"])
        status, body = fetch(base + "/snapshot?board=dept-x&profile=bob")
        assert json.loads(body)["tasks"] == []
        assert fetch(base + "/snapshot?bogus=1")[0] == 400
        status, body = fetch(base + "/snapshot?board=")  # blank value = no filter
        assert status == 200 and len(json.loads(body)["tasks"]) == 3
        assert fetch(base + "/snapshot?board=dept-x&board=dept-y")[0] == 400

        # Employee endpoint.
        status, body = fetch(base + "/employee/atlas")
        assert status == 200
        detail = json.loads(body)
        assert detail["name"] == "atlas" and detail["reasoning"] == "high"
        assert detail["tokens"]["total"] >= 873
        assert detail["task"]["id"] == "dept-x:t_run"
        assert detail["open_cards"] and detail["last_progress_ts"]
        assert detail["command"] == "Pi: job pb-1" and detail["command_source"] == "pi_job"
        # The activity taxonomy reaches the employee endpoint, and what it reports is
        # the snapshot's own answer: either the profile node's state verbatim, or an
        # aggregate whose nested list carries the very activity of that same job.
        activity = detail["activity"]
        assert activity is not None, detail.keys()
        assert set(activity) == {"state", "detail", "since_ts", "last_progress_ts", "nested"}
        assert activity["state"] in ACTIVITY_STATES
        snapshot = json.loads(fetch(base + "/snapshot")[1])
        node = next(entry for entry in snapshot["agents"]
                    if entry.get("kind") == "profile" and entry.get("profile") == "atlas")
        job = next(entry for entry in snapshot["pi_jobs"] if entry["job_id"] == "pb-1")
        assert job["activity"]["state"] in ACTIVITY_STATES
        assert detail["pi_jobs"][0]["activity"] == job["activity"]
        if node["activity"]["state"] != "unknown":
            assert activity == node["activity"]
        else:
            assert [entry["id"] for entry in activity["nested"]] == ["pi_job:pb-1"]
            assert activity["nested"][0]["state"] == job["activity"]["state"]
        assert fetch(base + "/employee/ghost")[0] == 404
        assert fetch(base + "/employee/")[0] == 404
        assert fetch(base + "/employee/atlas%2e%2e/x")[0] in (404, 400)
        assert fetch(base + "/employee/atlas", token=None)[0] == 401

        # Untouched legacy routes.
        assert fetch(base + "/history/24h")[0] == 503  # history disabled in this config
        assert fetch(base + "/history/day")[0] == 404
        assert fetch(base + "/kanban/task?bogus=1", )[0] == 400
        assert fetch(base + "/elsewhere")[0] == 404
    finally:
        instance.shutdown()
        instance.server_close()


def test_snapshot_stays_within_budget_with_team_fields(tmp_path):
    body = {key: [] for key in ()}
    big = "x" * 4096
    snapshot = {
        "at": "2026-01-01T00:00:00+00:00",
        "agents": [{"id": "profile:atlas", "kind": "profile", "name": "atlas", "profile": "atlas",
                    "state": "working", "reasoning": "high", "tokens": {"total": 1}, "note": big},
                   {"id": "hermes:keep", "kind": "hermes", "profile": "atlas", "note": big}],
        "runs": [], "issues": [], "links": [], "events": [], "piAgents": [], "piLinks": [],
        "recentPi": [], "recentPiDelegation": [], "tasks": [], "usage": [], "gpus": [],
        "services": [], "metrics": {},
        "pi_jobs": [{"job_id": f"j{index}", "profile": "atlas", "pad": big} for index in range(400)],
        "edges": [{"from": f"a{index}", "to": f"b{index}", "type": "delegate", "pad": big}
                  for index in range(400)],
        "stalls": [{"kind": "card", "id": "t", "profile": "atlas", "since_ts": None, "reason": big}],
        "employees": ["default", "atlas"],
        "sources": [{"id": "hermes", "label": "h", "status": "available", "detail": "d"},
                    {"id": "team", "label": "t", "status": "available", "detail": "d"}],
    }
    encoded = server.encode_snapshot(snapshot)
    assert len(encoded) <= server.MAX_SNAPSHOT_BYTES
    data = json.loads(encoded)
    assert len(data["pi_jobs"]) < 400 and len(data["edges"]) < 400
    assert any(node.get("kind") == "profile" for node in data["agents"])
    assert data["stalls"] == snapshot["stalls"] and data["employees"] == snapshot["employees"]
    team_source = next(entry for entry in data["sources"] if entry["id"] == "team")
    assert team_source["status"] == "partial"
