import json
import time

from conftest import MARKER, iso, write_config, write_soul, write_token_db

import team


def roster_home(tmp_path, profiles=("atlas", "bob"), marker=("atlas",), efforts=None):
    home = tmp_path / "hermes"
    write_config(home / "config.yaml", effort="xhigh")
    for name in profiles:
        write_soul(home / "profiles" / name / "SOUL.md", name, marker=name in marker)
        write_config(home / "profiles" / name / "config.yaml",
                     effort=(efforts or {}).get(name, "high"))
    return home


def test_roster_lead_plus_marked_profiles(tmp_path):
    home = roster_home(tmp_path)
    roster = team.discover_roster(home)
    assert [entry["name"] for entry in roster] == ["default", "atlas"]
    assert roster[0]["lead"] is True and roster[0]["reasoning"] == "xhigh"
    assert roster[1]["role"].startswith("atlas")
    # Unmarked "bob" is excluded; a home without a profiles dir degrades to lead only.
    assert team.discover_roster(tmp_path / "nothing")[0]["name"] == "default"


def test_reasoning_only_from_agent_section(tmp_path):
    home = tmp_path / "hermes"
    write_soul(home / "profiles" / "atlas" / "SOUL.md", "atlas")
    (home / "profiles" / "atlas" / "config.yaml").write_text(
        "model:\n  reasoning_effort: low\nagent:\n  temperature: 0.2\n", encoding="utf-8")
    roster = team.discover_roster(home)
    assert roster[1]["reasoning"] is None


def test_profile_tokens_sum_visible_sessions(tmp_path):
    home = tmp_path / "hermes"
    now = time.time()
    db = write_token_db(home / "profiles" / "atlas" / "state.db",
                        [("s1", now - 100, now - 10, 100, 40), ("s2", now - 50, now - 5, 5, 5)])
    with __import__("sqlite3").connect(db) as conn:
        conn.execute("UPDATE sessions SET hidden = 1 WHERE id = 's2'")
    tokens = team.profile_tokens(home, "atlas", time.monotonic() + 2)
    assert tokens["in"] == 100 and tokens["out"] == 40 and tokens["total"] == 140
    assert tokens["updated_ts"].startswith("20")
    assert team.profile_tokens(home, "ghost", time.monotonic() + 2) is None


def test_derive_state_precedence():
    assert team.derive_state(has_active_session=True, log_age_s=None) == "working"
    assert team.derive_state(log_age_s=30) == "idle"
    assert team.derive_state(log_age_s=30, has_running_card=True) == "working"
    assert team.derive_state(log_age_s=30, has_open_pi_job=True, has_blocked_card=True) == "waiting_pi"
    assert team.derive_state(log_age_s=9999, has_open_pi_job=True, has_blocked_card=True) == "waiting_pi"
    assert team.derive_state(log_age_s=9999, has_blocked_card=True, has_running_card=True) == "blocked"
    assert team.derive_state(log_age_s=9999, has_running_card=True) == "stalled"
    assert team.derive_state(log_age_s=99_999) == "idle"
    assert team.derive_state(log_age_s=None) == "unknown"


def test_node_state_mapping():
    assert team.node_state({"status": "streaming"}) == "working"
    assert team.node_state({"status": "stalled"}) == "stalled"
    assert team.node_state({"status": "ready"}) == "idle"
    assert team.node_state({"status": "whatever"}) == "unknown"


def test_extract_artifacts():
    text = "Done. Report at /home/hermes/reports/final.md, config /etc/app.yaml skipped. See /tmp/a/b.log!!"
    assert team.extract_artifacts(text) == ["/home/hermes/reports/final.md", "/etc/app.yaml", "/tmp/a/b.log"]
    assert team.extract_artifacts("no paths here at all") == []
    assert team.extract_artifacts(None) == []
    many = " ".join(f"/a/b/c{i}.md" for i in range(10))
    assert len(team.extract_artifacts(many)) == team.MAX_ARTIFACTS_PER_JOB


JOB_DOC = {
    "job_id": "pb-1", "status": "running", "created_at": 1000.0, "started_at": 1040.0,
    "updated_at": 1090.0, "task": "work on [kanban:dept-x/t_42]", "pi_thinking": "high",
    "origin": {"profile": "atlas", "platform": "telegram"},
    "queue": {"queued_at": 1010.0, "started_at": 1040.0},
    "wake": {"routed": "gateway:telegram", "delivered": True},
    "delivery": {"attempted": True},
    "watchdog": {"state": "suspected_stall", "suspected_since": 1080.0},
    "final_result": "wrote /home/hermes/out/report.md",
}


def test_parse_job_contract():
    job = team.parse_job("pb-dir", JOB_DOC, now=1200.0)
    assert job["job_id"] == "pb-1" and job["profile"] == "atlas"
    assert job["board"] == "dept-x" and job["task"] == "t_42"
    assert job["status"] == "running" and job["open"] is True and job["pi_thinking"] == "high"
    assert job["durations"] == {"queue": 30.0, "wait": 40.0, "run": 160.0}  # run counts live until now
    assert job["wake_routed"] == "gateway:telegram" and job["wake_delivered"] is True
    assert job["delivery_attempted"] is True
    assert job["watchdog"] == {"state": "suspected_stall", "since_ts": iso(1080.0)}
    assert job["artifacts"] == ["/home/hermes/out/report.md"]
    assert job["created_at"] == iso(1000.0)


def test_parse_job_closed_without_finished_at():
    doc = dict(JOB_DOC, status="completed", finished_at=None, started_at=None)
    doc.pop("finished_at", None)
    job = team.parse_job("pb-dir", doc, now=2000.0)
    assert job["open"] is False
    assert job["durations"]["run"] == 50.0  # updated_at closes the run window


def test_collect_pi_jobs_bounds_and_garbage(tmp_path):
    from conftest import write_job
    bridge = tmp_path / "pi-bridge"
    now = time.time()
    for index in range(5):
        write_job(bridge, f"pb-{index}", dict(JOB_DOC, job_id=f"pb-{index}"), now - index * 10)
    bad = write_job(bridge, "pb-bad", {}, now)
    (bad / "job.json").write_text("{not json", encoding="utf-8")
    jobs = team.collect_pi_jobs(bridge, now, limit=3)
    assert [job["job_id"] for job in jobs] == ["pb-0", "pb-1", "pb-2"]  # newest first, bounded
    assert team.collect_pi_jobs(tmp_path / "nothing", now) == []
    assert team.collect_pi_jobs(None, now) == []


def test_collect_pi_jobs_ignores_non_directories(tmp_path):
    bridge = tmp_path / "pi-bridge" / "jobs"
    bridge.mkdir(parents=True)
    (bridge / "stray.txt").write_text("x", encoding="utf-8")
    assert team.collect_pi_jobs(tmp_path / "pi-bridge", time.time()) == []


def test_derive_edges():
    tasks = [{"id": "dept-x:t_1", "assignee": "atlas", "createdBy": "pixel",
              "comments": [{"author": "lead", "body": "[bind worker pid 1]"},
                           {"author": "atlas", "body": "[bind self]"}]}]
    jobs = [{"job_id": "pb-9", "profile": "atlas"}]
    events = [{"kind": "message_agent", "profile": "atlas", "target": "titan"}]
    edges = team.derive_edges(tasks, jobs, events)
    assert {"from": "pixel", "to": "card:dept-x:t_1", "type": "delegate"} in edges
    assert {"from": "lead", "to": "card:dept-x:t_1", "type": "handoff"} in edges
    assert {"from": "atlas", "to": "pi_job:pb-9", "type": "pi_job"} in edges
    assert {"from": "atlas", "to": "titan", "type": "dm"} in edges
    many = [{"id": f"b:t{i}", "assignee": f"p{i}", "createdBy": "lead"} for i in range(500)]
    assert len(team.derive_edges(many, jobs, events)) == team.MAX_EDGES


def delegate_edges(team_module, task):
    return [edge for edge in team_module.derive_edges([task], [], []) if edge["type"] == "delegate"]


def test_delegate_edge_from_creator_not_assignee():
    # (a) creator and assignee differ: the delegation belongs to the creator.
    edges = delegate_edges(team, {"id": "dept-x:t_1", "assignee": "atlas", "createdBy": "pixel"})
    assert edges == [{"from": "pixel", "to": "card:dept-x:t_1", "type": "delegate"}]


def test_delegate_edge_falls_back_to_foreign_bind():
    # (b) self-created card, but a foreign [bind names the delegator; handoff stays.
    task = {"id": "dept-x:t_1", "assignee": "atlas", "createdBy": "atlas",
            "comments": [{"author": "lead", "body": "[bind atlas pid 7]"}]}
    edges = team.derive_edges([task], [], [])
    assert {"from": "lead", "to": "card:dept-x:t_1", "type": "delegate"} in edges
    assert {"from": "lead", "to": "card:dept-x:t_1", "type": "handoff"} in edges


def test_no_delegate_edge_without_a_real_delegator():
    # (c) assignee created and bound the card itself: no delegation happened.
    task = {"id": "dept-x:t_1", "assignee": "atlas", "createdBy": "atlas",
            "comments": [{"author": "atlas", "body": "[bind self]"}]}
    assert delegate_edges(team, task) == []
    assert delegate_edges(team, {"id": "dept-x:t_2", "assignee": "atlas"}) == []


def test_creator_outranks_bind_author_for_delegate():
    # (d) creator wins the delegate edge; the binder still owns the handoff edge.
    task = {"id": "dept-x:t_1", "assignee": "atlas", "createdBy": "lead",
            "comments": [{"author": "pixel", "body": "[bind atlas]"}]}
    edges = team.derive_edges([task], [], [])
    assert {"from": "lead", "to": "card:dept-x:t_1", "type": "delegate"} in edges
    assert {"from": "pixel", "to": "card:dept-x:t_1", "type": "handoff"} in edges
    assert not [edge for edge in edges if edge["type"] == "delegate" and edge["from"] != "lead"]


def test_invalid_creator_name_falls_back_to_bind():
    # (e) a creator name outside PROFILE_NAME never reaches the graph.
    task = {"id": "dept-x:t_1", "assignee": "atlas", "createdBy": "bad name!",
            "comments": [{"author": "lead", "body": "[bind atlas]"}]}
    assert delegate_edges(team, task) == [{"from": "lead", "to": "card:dept-x:t_1", "type": "delegate"}]
    assert delegate_edges(team, {"id": "dept-x:t_2", "assignee": "atlas",
                                 "createdBy": "bad name!"}) == []


def test_derive_stalls():
    now = 2000.0
    tasks = [{"id": "b:t_old", "status": "running", "assignee": "atlas", "updatedAt": iso(100.0)},
             {"id": "b:t_new", "status": "running", "assignee": "bob", "updatedAt": iso(1990.0)}]
    jobs = [{"job_id": "pb-s", "profile": "atlas", "open": True,
             "watchdog": {"state": "suspected_stall", "since_ts": iso(1500.0)}},
            {"job_id": "pb-ok", "profile": "bob", "open": True, "watchdog": {"state": "healthy"}}]
    agents = [{"id": "hermes:deadbeef", "kind": "hermes", "profile": "atlas", "status": "streaming",
               "updatedAt": iso(1000.0)},
              {"id": "worker:x", "kind": "worker", "profile": "atlas", "status": "ready",
               "updatedAt": iso(1000.0)}]
    stalls = team.derive_stalls(tasks, jobs, agents, worker_stall_s=900, card_stall_s=1800, now=now)
    kinds = {(entry["kind"], entry["id"]) for entry in stalls}
    assert kinds == {("card", "b:t_old"), ("pi_job", "pi_job:pb-s"), ("session", "hermes:deadbeef")}
    assert all(entry["since_ts"] and entry["reason"] for entry in stalls)
    assert len(team.derive_stalls(tasks * 10, jobs * 10, agents * 10,
                                  worker_stall_s=1, card_stall_s=1, now=now)) <= team.MAX_STALLS
