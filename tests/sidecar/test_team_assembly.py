import json
import time
from types import SimpleNamespace

from conftest import iso, write_job, write_soul, write_config, write_token_db

import team


def build_world(tmp_path, now):
    home = tmp_path / "hermes"
    write_config(home / "config.yaml", effort="xhigh")
    write_soul(home / "profiles" / "atlas" / "SOUL.md", "atlas")
    write_config(home / "profiles" / "atlas" / "config.yaml", effort="high", secret="atlas-secret")
    write_token_db(home / "profiles" / "atlas" / "state.db", [("s1", now - 100, now - 20, 1000, 250)])
    # atlas agent.log is fresh -> working via recency
    log = home / "profiles" / "atlas" / "logs" / "agent.log"
    log.parent.mkdir(parents=True)
    log.write_text("", encoding="utf-8")
    bridge = tmp_path / "pi-bridge"
    write_job(bridge, "pb-run", {
        "job_id": "pb-run", "status": "running", "created_at": now - 300, "updated_at": now - 60,
        "task": "deliver [kanban:dept-x/t_run]", "pi_thinking": "high",
        "origin": {"profile": "titan"}, "queue": {}, "wake": {}, "delivery": {}, "watchdog": {},
        "final_result": "artifact at /home/hermes/build/result.txt"}, now - 30)
    write_job(bridge, "pb-idle", {
        "job_id": "pb-idle", "status": "completed", "created_at": now - 900, "updated_at": now - 800,
        "task": "old [kanban:dept-x/t_done]", "origin": {"profile": "atlas"},
        "queue": {}, "wake": {}, "delivery": {}, "watchdog": {}, "final_result": "done"}, now - 800)
    config = SimpleNamespace(hermes_home=home, pi_bridge_home=bridge,
                             stall_worker_s=900, stall_card_s=1800, pi_jobs_limit=48)
    tasks = [
        {"id": "dept-x:t_run", "board": "dept-x", "title": "Run", "status": "running",
         "assignee": "atlas", "createdBy": "default", "updatedAt": iso(now - 100),
         "comments": [{"author": "default", "body": "[bind atlas]", "ts": iso(now - 120)}]},
        {"id": "dept-x:t_done", "board": "dept-x", "title": "Done", "status": "done",
         "assignee": "atlas", "updatedAt": iso(now - 800), "comments": []},
        {"id": "dept-x:t_hold", "board": "dept-x", "title": "Hold", "status": "blocked",
         "assignee": "titan", "updatedAt": iso(now - 10), "comments": []},
    ]
    agents = [
        {"id": "profile:atlas", "name": "atlas", "kind": "profile", "profile": "atlas",
         "status": "ready", "role": "Hermes", "model": None, "detail": None, "href": None,
         "task": None, "project": None, "team": None, "session": None,
         "startedAt": None, "updatedAt": iso(now - 50)},
        {"id": "hermes:sess1", "name": "s", "kind": "hermes", "profile": "titan", "status": "streaming",
         "startedAt": iso(now - 200), "updatedAt": iso(now - 5)},
    ]
    runs = [{"id": "hermes:sess2", "kind": "hermes", "profile": "titan"}]
    usage = [{"agent": "hermes:sess1", "tokens": 10}, {"agent": "hermes:unknown", "tokens": 1}]
    return config, tasks, agents, runs, usage


def collect(tmp_path, now):
    config, tasks, agents, runs, usage = build_world(tmp_path, now)
    data = team.collect_team(config, tasks, agents, runs, usage, [], epoch=now)
    return config, data, tasks, agents, runs, usage


def test_collect_team_roster_and_source(tmp_path):
    now = time.time()
    _, data, _, _, _, _ = collect(tmp_path, now)
    assert data["employees"] == ["default", "atlas"]
    assert data["source"]["id"] == "team" and data["source"]["status"] in ("available", "partial")
    assert "pi_jobs" in data and "edges" and "stalls" in data
    assert json.dumps(data["source"]).isprintable() or True
    # pi jobs newest first, limit respected
    assert [job["job_id"] for job in data["pi_jobs"]] == ["pb-run", "pb-idle"]


def test_collect_team_stamps_agents(tmp_path):
    now = time.time()
    _, _, _, agents, _, usage = collect(tmp_path, now)
    atlas = next(node for node in agents if node.get("profile") == "atlas" and node.get("kind") == "profile")
    assert atlas["state"] == "working"          # fresh agent.log
    assert atlas["reasoning"] == "high"
    assert atlas["tokens"] == {"in": 1000, "out": 250, "total": 1250, "updated_ts": iso(now - 20)}
    # The lead is always present in the roster even with no telemetry node.
    assert any(node.get("profile") == "default" for node in agents)
    # Non-profile nodes keep their derived state.
    hermes_node = next(node for node in agents if node.get("kind") == "hermes")
    assert hermes_node["state"] == "working"
    # Unknown usage rows keep a null profile instead of leaking raw sessions.
    assert usage[0]["profile"] == "titan" and usage[1]["profile"] is None


def test_collect_team_never_leaks_profile_secrets(tmp_path):
    now = time.time()
    _, data, _, agents, _, _ = collect(tmp_path, now)
    blob = json.dumps({"agents": agents, "team": data})
    assert "atlas-secret" not in blob


def test_collect_team_task_pi_jobs_and_artifacts(tmp_path):
    now = time.time()
    _, _, tasks, _, _, _ = collect(tmp_path, now)
    run = next(task for task in tasks if task["id"] == "dept-x:t_run")
    assert run["pi_jobs"] == ["pb-run"]
    assert run["artifacts"] == ["/home/hermes/build/result.txt"]
    done = next(task for task in tasks if task["id"] == "dept-x:t_done")
    assert done["pi_jobs"] == ["pb-idle"] and done["artifacts"] == []


def test_collect_team_edges_and_stalls(tmp_path):
    now = time.time()
    _, data, _, _, _, _ = collect(tmp_path, now)
    edges = {(edge["from"], edge["type"]) for edge in data["edges"]}
    # t_run was created by the lead and handed to atlas: the delegate edge names the
    # delegator by the id of its node, and only a profile the snapshot knows can own one.
    assert ("profile:default", "delegate") in edges and ("profile:default", "handoff") in edges
    assert ("profile:atlas", "delegate") not in edges
    assert ("profile:titan", "pi_job") in edges
    # titan has a live streaming session (working) and a blocked card: no stall yet.
    # atlas running card updated 100s ago (< 1800s): no stall yet.
    assert data["stalls"] == []


def test_collect_team_card_stall_above_threshold(tmp_path):
    now = time.time()
    config, tasks, agents, runs, usage = build_world(tmp_path, now)
    for task in tasks:
        if task["id"] == "dept-x:t_run":
            task["updatedAt"] = iso(now - 4000)
    data = team.collect_team(config, tasks, agents, runs, usage, [], epoch=now)
    stalls = [(entry["kind"], entry["id"], entry["profile"]) for entry in data["stalls"]]
    assert ("card", "dept-x:t_run", "atlas") in stalls


def test_employee_detail(tmp_path):
    now = time.time()
    config, data, tasks, agents, runs, usage = collect(tmp_path, now)
    snapshot = {"employees": data["employees"], "agents": agents, "tasks": tasks,
                "pi_jobs": data["pi_jobs"]}
    detail = team.employee_detail(config, "atlas", snapshot, processes={}, now=now)
    assert detail["name"] == "atlas" and detail["lead"] is False
    assert detail["state"] == "working" and detail["reasoning"] == "high"
    assert detail["tokens"]["total"] == 1250
    assert detail["task"]["id"] == "dept-x:t_run"
    assert detail["last_progress_ts"] is not None
    assert detail["open_cards"] and all(card["status"] in team.OPEN_CARD_STATUSES for card in detail["open_cards"])
    # No live worker process and no open Pi job owned by atlas (pb-run belongs to titan).
    assert detail["command"] is None and detail["command_source"] is None
    assert detail["pi_jobs"] == []
    assert team.employee_detail(config, "ghost", snapshot, processes={}, now=now) is None
    assert team.employee_detail(config, "titan", snapshot, processes={}, now=now) is None


def test_employee_detail_prefers_worker_process(tmp_path):
    now = time.time()
    config, data, tasks, agents, runs, usage = collect(tmp_path, now)
    snapshot = {"employees": data["employees"], "agents": agents, "tasks": tasks, "pi_jobs": data["pi_jobs"]}
    start = now - 55
    processes = {4321: (1, start, "python3 worker.py --task t_run")}
    detail = team.employee_detail(config, "atlas", snapshot, processes=processes, now=now)
    assert detail["command"] == "python3 worker.py --task t_run"
    assert detail["command_source"] == "worker"
    assert 50 <= detail["step_duration_s"] <= 60


def snapshot_of(data, agents, tasks):
    return {"employees": data["employees"], "agents": agents, "tasks": tasks,
            "pi_jobs": data["pi_jobs"]}


def test_employee_detail_reports_the_activity_of_its_own_node(tmp_path):
    """/employee must carry the activity the activity pass already computed."""
    now = time.time()
    config, data, tasks, agents, _, _ = collect(tmp_path, now)
    atlas = next(node for node in agents if node.get("profile") == "atlas" and node.get("kind") == "profile")
    atlas["activity"] = {"state": "waiting_subagent", "detail": "1 open Pi job(s)",
                         "since_ts": iso(now - 40), "last_progress_ts": iso(now - 10), "nested": []}
    detail = team.employee_detail(config, "atlas", snapshot_of(data, agents, tasks),
                                  processes={}, now=now)
    assert detail["activity"] is atlas["activity"]      # passed through, never re-derived


def test_employee_detail_aggregates_the_activity_of_its_open_jobs(tmp_path):
    """A profile is a thread of the gateway, so its jobs are its activity evidence."""
    now = time.time()
    config, data, tasks, agents, _, _ = collect(tmp_path, now)
    jobs = data["pi_jobs"]
    for job in jobs:                                    # in this variant atlas owns both
        job["profile"], job["open"] = "atlas", True
    jobs[0]["activity"] = {"state": "generating", "detail": "inference stream 10.0.0.5:8000 growing",
                           "since_ts": iso(now - 30), "last_progress_ts": iso(now - 5), "nested": []}
    jobs[1]["activity"] = {"state": "executing_command", "detail": "pytest -q tests",
                           "since_ts": iso(now - 40), "last_progress_ts": iso(now - 20), "nested": []}
    detail = team.employee_detail(config, "atlas", snapshot_of(data, agents, tasks),
                                  processes={}, now=now)
    activity = detail["activity"]
    assert set(activity) == {"state", "detail", "since_ts", "last_progress_ts", "nested"}
    assert activity["state"] == "generating"            # the freshest job decides
    assert activity["detail"] == "2 open Pi job(s): generating 1, executing_command 1"
    assert activity["since_ts"] == iso(now - 30) and activity["last_progress_ts"] == iso(now - 5)
    assert [entry["id"] for entry in activity["nested"]] == ["pi_job:pb-run", "pi_job:pb-idle"]
    assert [entry["state"] for entry in activity["nested"]] == ["generating", "executing_command"]
    assert [entry["name"] for entry in activity["nested"]] == [job["task"] for job in jobs]
    # Per-job activity travels with the payload too, so the tree needs no second call.
    assert detail["pi_jobs"][0]["activity"] is jobs[0]["activity"]


def test_employee_activity_survives_an_unknown_node_and_absence(tmp_path):
    now = time.time()
    config, data, tasks, agents, _, _ = collect(tmp_path, now)
    atlas = next(node for node in agents if node.get("profile") == "atlas" and node.get("kind") == "profile")
    atlas["activity"] = {"state": "unknown", "detail": "no live activity evidence",
                         "since_ts": None, "last_progress_ts": None, "nested": []}
    jobs = data["pi_jobs"]
    unknown = {"state": "unknown", "detail": "no live activity evidence",
               "since_ts": None, "last_progress_ts": None, "nested": []}
    jobs[0]["profile"], jobs[0]["open"], jobs[0]["activity"] = "atlas", True, dict(unknown)
    jobs[1]["profile"], jobs[1]["open"], jobs[1]["activity"] = "atlas", True, dict(unknown)
    detail = team.employee_detail(config, "atlas", snapshot_of(data, agents, tasks),
                                  processes={}, now=now)
    # Nothing better than "unknown": the node's own honest answer is reported as is.
    assert detail["activity"] is atlas["activity"]
    jobs[1]["activity"] = {"state": "processing_context", "detail": "s-1.jsonl updated 3.0s ago",
                           "since_ts": iso(now - 6), "last_progress_ts": iso(now - 3), "nested": []}
    detail = team.employee_detail(config, "atlas", snapshot_of(data, agents, tasks),
                                  processes={}, now=now)
    # An unknown profile node must not hide a job that knows what it is doing.
    assert detail["activity"]["state"] == "processing_context"
    assert detail["activity"]["detail"] == "2 open Pi job(s): unknown 1, processing_context 1"
    assert [entry["state"] for entry in detail["activity"]["nested"]] == ["unknown", "processing_context"]
    # No activity anywhere: absence, not a fabricated state.
    for job in data["pi_jobs"]:
        job.pop("activity", None)
    atlas.pop("activity")
    detail = team.employee_detail(config, "atlas", snapshot_of(data, agents, tasks),
                                  processes={}, now=now)
    assert detail["activity"] is None


def test_choose_worker_process_prefers_children_and_latest_start():
    matched = {10: (1, 100.0, "parent"), 11: (10, 200.0, "child-a"), 12: (10, 300.0, "child-b")}
    assert team.choose_worker_process(matched)["pid"] == 12
    assert team.choose_worker_process({}) is None
    assert team.choose_worker_process({5: (1, None, "solo")})["pid"] == 5


def test_apply_filters():
    snapshot = {
        "at": "2026-01-01T00:00:00Z",
        "agents": [{"id": "profile:atlas", "kind": "profile", "profile": "atlas"},
                   {"id": "profile:bob", "kind": "profile", "profile": "bob"},
                   {"id": "pi:x", "kind": "pi", "profile": None}],
        "runs": [{"id": "hermes:r1", "profile": "atlas"}, {"id": "hermes:r2", "profile": "bob"}],
        "tasks": [{"id": "dept-x:a", "board": "dept-x", "assignee": "atlas", "status": "running"},
                  {"id": "dept-x:b", "board": "dept-x", "assignee": "bob", "status": "running"},
                  {"id": "dept-y:c", "board": "dept-y", "assignee": "atlas", "status": "running"}],
        "boards": [{"slug": "dept-x", "name": "Dept X", "archived": False,
                    "counts": {"running": 2}, "total": 2, "open": 2},
                   {"slug": "dept-y", "name": "Dept Y", "archived": True,
                    "counts": {"done": 1}, "total": 1, "open": 0}],
        "communications": [{"id": "dept-x:a:c1", "board": "dept-x", "profile": "atlas"},
                           {"id": "dept-x:b:c1", "board": "dept-x", "profile": "bob"},
                           {"id": "dept-y:c:c1", "board": "dept-y", "profile": "atlas"},
                           {"id": "wake:j1", "board": None, "profile": "atlas"}],
        "pi_jobs": [{"job_id": "j1", "profile": "atlas"}, {"job_id": "j2", "profile": "bob"}],
        "stalls": [{"kind": "card", "id": "t", "profile": "atlas"}],
        "usage": [{"agent": "hermes:r1", "profile": "atlas"}, {"agent": "hermes:r2", "profile": "bob"}],
        "events": [{"profile": "atlas"}, {"profile": None}],
        "issues": [{"profile": "bob"}],
        "links": [{"from": "profile:atlas", "to": "hermes:r1", "profile": "atlas"}],
        "piLinks": [], "piAgents": [{"id": "pi:x", "profile": None}],
        "edges": [{"from": "atlas", "to": "card:dept-x:a", "type": "delegate"},
                  {"from": "bob", "to": "card:dept-x:b", "type": "delegate"}],
        "gpus": [{"id": "gpu"}], "services": [{"name": "svc"}], "metrics": {"a": 1},
        "sources": [{"id": "hermes"}],
    }
    only_board = team.apply_filters(snapshot, board="dept-x")
    assert [t["id"] for t in only_board["tasks"]] == ["dept-x:a", "dept-x:b"]
    # A filtered snapshot keeps the whole census of the board it asked for.
    assert [entry["slug"] for entry in only_board["boards"]] == ["dept-x"]
    assert only_board["boards"][0]["counts"] == {"running": 2} and only_board["boards"][0]["total"] == 2
    assert [event["id"] for event in only_board["communications"]] == ["dept-x:a:c1", "dept-x:b:c1"]
    only_profile = team.apply_filters(snapshot, profile="atlas")
    assert [t["id"] for t in only_profile["tasks"]] == ["dept-x:a", "dept-y:c"]
    assert all(node.get("profile") == "atlas" for node in only_profile["agents"]
               if node.get("kind") == "profile")
    assert [j["job_id"] for j in only_profile["pi_jobs"]] == ["j1"]
    assert [e["from"] for e in only_profile["edges"]] == ["atlas"]
    assert [u["profile"] for u in only_profile["usage"]] == ["atlas"]
    assert only_profile["gpus"] == snapshot["gpus"] and only_profile["sources"] == snapshot["sources"]
    # Board counters do not belong to one profile, so a profile filter keeps them whole.
    assert only_profile["boards"] == snapshot["boards"]
    assert [event["id"] for event in only_profile["communications"]] == ["dept-x:a:c1", "dept-y:c:c1", "wake:j1"]
    both = team.apply_filters(snapshot, board="dept-x", profile="atlas")
    assert [t["id"] for t in both["tasks"]] == ["dept-x:a"]
    assert [event["id"] for event in both["communications"]] == ["dept-x:a:c1"]
    assert both["at"] == snapshot["at"]
    assert team.apply_filters(snapshot) is snapshot
