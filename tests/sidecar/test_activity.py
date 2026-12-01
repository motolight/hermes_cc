"""Activity taxonomy: rule order, caps, evidence fallbacks and in-place stamping.

Everything here runs on synthetic evidence; no /proc, ss, GPU or model call is
required (the module's real readers are exercised on the host separately).
"""

import ipaddress
import json
import os
import tempfile
import time
import types

import pytest
from conftest import iso

import activity
from activity import (ACTIVITY_STATES, ANY_PI, MAX_CHILDREN, MAX_NESTED_TOTAL, NO_PI,
                      ActivitySources, ActivityTracker, classify_node, collect_activity,
                      endpoint_of, file_age, job_facts, parse_proc_net_tcp, parse_ss_streams,
                      roster_by_profile, session_ages, session_dir_name, utc)


ENDPOINT = ("10.0.0.5", 8000)          # classify_node normalises this spelling
EP = (ipaddress.ip_address("10.0.0.5"), 8000)   # what endpoint_of produces
T0 = 1_700_000_000.0
NOW = T0 + 600.0
RUNNER = "python3 -m pi_bridge.runner --job pb-1"
PI = "/usr/local/bin/pi --session s-1"
TREE = {100: (1, T0, RUNNER), 101: (100, T0 + 1, PI)}


def stream(pid, raddr="10.0.0.5", rport=8000, state="ESTAB", growth=None, received=None):
    return {"state": state, "laddr": "192.168.2.10", "lport": 40000 + pid,
            "raddr": raddr, "rport": rport, "pid": pid, "ino": pid * 10,
            "bytes_received": received, "growth": growth}


def classify(tree, roots, **kwargs):
    kwargs.setdefault("now", NOW)
    kwargs.setdefault("fresh_s", 45)
    kwargs.setdefault("stall_s", 600)
    kwargs.setdefault("endpoint", ENDPOINT)
    return classify_node(tree=tree, root_pids=roots, **kwargs)


def pi_job_document(pid=100, pi_pid=101, status="running", queue_state=None,
                    watchdog_state="healthy", activity_age=1.0, cwd="/home/u/proj",
                    turns=True):
    watchdog = {"state": watchdog_state}
    if activity_age is not None:
        watchdog["last_activity_at"] = iso(NOW - activity_age)
    return {"job_id": "pb-1", "origin": {"profile": "atlas"}, "status": status,
            "queue": {"state": queue_state or "running", "class": "work",
                      "queued_at": iso(NOW - 12.34)},
            "watchdog": watchdog,
            "updated_at": iso(NOW - 1.0), "created_at": iso(NOW - 300.0),
            "last_run": {"pid": pid},
            "turns": ([{"pi_pid": pi_pid, "pi_start": None, "finished_at": None}] if turns else []),
            "cwd": cwd, "pi_session_file": None, "pi_session_id": "s-1"}


def queued_document():
    document = pi_job_document(status="queued", queue_state="waiting")
    document["queue"]["class"] = "chat"
    document["queue"]["queued_at"] = iso(NOW - 30.0)
    document["last_run"], document["turns"] = {}, []
    return document


def facts(**kwargs):
    return job_facts(pi_job_document(**kwargs), NOW)


# --- contract of the activity object -----------------------------------------

def test_activity_states_are_the_documented_eight():
    assert ACTIVITY_STATES == ("generating", "processing_context", "executing_command",
                               "waiting_subagent", "waiting_inference_slot", "waiting_external",
                               "suspected_stall", "unknown")


def test_activity_state_shape_and_bounds():
    state = activity.activity_state("generating", "x" * 500, since_ts=NOW,
                                    last_progress_ts=NOW, nested=[{"id": "a"}])
    assert set(state) == {"state", "detail", "since_ts", "last_progress_ts", "nested"}
    assert len(state["detail"]) == 200 and state["nested"] == [{"id": "a"}]
    assert activity.activity_state("teleporting")["state"] == "unknown"
    assert activity.activity_state("generating", "a\x00  b")["detail"] == "a b"


def test_malformed_evidence_still_lands_in_the_closed_set():
    """No combination of broken evidence may produce an off-taxonomy state."""
    cases = ({"tree": {}, "roots": []},
             {"tree": {1: (0, NOW, PI)}, "roots": [1], "streams": [{}, 7, None]},
             {"tree": None, "roots": None, "vllm": None, "jsonl_ages": None},
             {"tree": {1: ()}, "roots": [1], "job": {"status": "x", "open": True}},
             {"tree": {1: (0, "nope", PI)}, "roots": [1], "children": {1: [2]},
              "subagent_names": {"a": None}, "jsonl_ages": {"f": "x"}},
             {"tree": {1: (0, T0, PI)}, "roots": [1], "job": None,
              "delegated": [{"job_id": "x"}], "streams": None})
    for case in cases:
        assert classify(**case)["state"] in ACTIVITY_STATES, case


# --- evidence readers: parsers ----------------------------------------------

SS_SAMPLE = """State      Recv-Q Send-Q Local Address:Port Peer Address:PortProcess
ESTAB      0      0      192.168.2.10:45000 10.0.0.5:8000 users:(("pi",pid=101,fd=14)) timer:(keepalive,5ms,0) ino:99 sk:1 <->
\t ts sack cubic bytes_sent:512 bytes_received:4096 segs_out:11
SYN-SENT   0      1      192.168.2.10:52000 8.8.8.8:443 users:(("node",pid=77,fd=27)) ino:100
ESTAB      0      0      127.0.0.1:8000 127.0.0.1:55000 timer:(keepalive,5ms,0) ino:101
ESTAB      0      0      192.168.2.10:45001 10.0.0.5:8000 users:(("pi",pid=101,fd=15),("pi",pid=100,fd=15)) ino:102
"""


def test_parse_ss_streams_reads_pid_inode_and_byte_counter():
    records = parse_ss_streams(SS_SAMPLE)
    assert len(records) == 5          # four sockets, one of them shared by two processes
    first = records[0]
    assert first["state"] == "ESTAB" and first["pid"] == 101 and first["ino"] == 99
    assert (first["laddr"], first["lport"]) == ("192.168.2.10", 45000)
    assert (first["raddr"], first["rport"]) == ("10.0.0.5", 8000)
    assert first["bytes_received"] == 4096
    # A socket without process info stays unattributed instead of being dropped.
    assert records[2]["pid"] is None and records[2]["bytes_received"] is None
    # Two processes sharing a socket produce one record each; the counter line
    # belongs to the socket, so both copies carry it.
    shared = [item for item in records if item["ino"] == 102]
    assert [item["pid"] for item in shared] == [101, 100]


def test_parse_proc_net_tcp_decodes_hex_addresses_and_states():
    text = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt"
            "   uid  timeout inode\n"
            "   0: 0100007F:1F40 0100007F:D9CB 01 00000000:00000000 02:00000305 00000000"
            "  1002        0 101987682 2 0000000000000000 20 4 30 26 26\n"
            "   1: 6702A8C0:2253 7002A8C0:D9CB 02 00000000:00000000 02:00000305 00000000"
            "  1002        0 555 2 0000000000000000 20 4 30 26 26\n")
    records = parse_proc_net_tcp(text, family=4)
    assert [(r["state"], r["laddr"], r["lport"], r["raddr"], r["rport"], r["ino"], r["pid"])
            for r in records] == [
        ("ESTAB", "127.0.0.1", 8000, "127.0.0.1", 55755, 101987682, None),
        ("SYN-SENT", "192.168.2.103", 8787, "192.168.2.112", 55755, 555, None)]
    v6 = parse_proc_net_tcp(
        "  sl  local_address rem_address st ...\n"
        "   0: 00000000000000000000000001000000:1F40 0000000000000000FFFF00000100007F:1F40"
        " 0A 00000000:00000000 00:00000000 00000000     0        0 1 2 3\n", family=10)
    # An IPv4-mapped word is an IPv4 connection: reported the way ss reports it,
    # canonically, because str() of a mapped address differs between Pythons
    # (3.12 gives "::ffff:7f00:1") and never compares equal to the IPv4 endpoint.
    assert (v6[0]["state"], v6[0]["laddr"], v6[0]["raddr"]) == ("LISTEN", "::1", "127.0.0.1")
    assert parse_proc_net_tcp("garbage\nmore garbage\n", family=4) == []


def test_endpoint_of_normalises_origins_and_rejects_junk():
    assert endpoint_of(types.SimpleNamespace(host="10.0.0.5", port="8000")) == EP
    assert endpoint_of("http://10.0.0.5:8000/metrics") == EP
    assert endpoint_of(ENDPOINT) == EP            # already-normalised pairs included
    assert endpoint_of(types.SimpleNamespace(host="[::1]", port=3000)) is not None
    assert endpoint_of(None) is None and endpoint_of("http://localhost/metrics") is None
    assert endpoint_of(types.SimpleNamespace(host="not-an-ip", port=8000)) is None
    # A dual-stack endpoint spelling must match what ss reports for the same socket.
    assert endpoint_of("http://[::ffff:10.0.0.5]:8000/metrics") == EP
    assert endpoint_of("http://[::1]:3000/metrics") == (ipaddress.IPv6Address("::1"), 3000)


def test_a_dual_stack_endpoint_socket_is_still_recognised_as_mine():
    """/proc/net/tcp6 writes an IPv4 peer as IPv4-mapped; ss writes it as IPv4."""
    mapped = classify(TREE, [100], streams=[stream(101, raddr="::ffff:10.0.0.5",
                                                   growth=4096)], job=facts())
    assert mapped["state"] == "generating"
    assert mapped["detail"] == "inference stream 10.0.0.5:8000 growing (+4096B since last scrape)"


# --- evidence readers: job projection, sessions, roster ---------------------

def test_job_facts_projects_only_what_the_rules_need():
    projected = facts()
    assert projected["job_id"] == "pb-1" and projected["profile"] == "atlas"
    assert projected["open"] is True and projected["job_class"] == "work"
    assert projected["queue_state"] == "running" and projected["queue_age_s"] == 12.3
    assert projected["runner_pid"] == 100 and projected["pi_pid"] == 101
    assert projected["active_turn"] is True and projected["cwd"] == "/home/u/proj"
    assert projected["watchdog_state"] == "healthy"
    assert projected["watchdog_activity_ts"] == NOW - 1.0
    closed = job_facts(pi_job_document(status="completed"), NOW)
    assert closed["open"] is False and closed["active_turn"] is False
    assert job_facts(None, NOW)["status"] == "unknown"


def test_read_job_document_refuses_traversal_and_bad_json(tmp_path):
    with pytest.raises(ValueError):
        activity.read_job_document(None, "pb-1")
    for bad in ("../evil", "a/b", "", None, "x" * 200, "pb;rm -rf"):
        with pytest.raises(ValueError):
            activity.read_job_document(tmp_path, bad)
    directory = tmp_path / "jobs" / "pb-1"
    directory.mkdir(parents=True)
    (directory / "job.json").write_text('{"job_id": "pb-1"}')
    assert activity.read_job_document(tmp_path, "pb-1") == {"job_id": "pb-1"}
    (directory / "job.json").write_text("[1, 2]")
    with pytest.raises(ValueError):
        activity.read_job_document(tmp_path, "pb-1")


def test_session_dir_name_and_file_age():
    assert session_dir_name("/home/u/proj") == "--home-u-proj--"
    assert session_dir_name("") is None
    assert file_age("/nonexistent/nope.jsonl", time.time()) is None
    with tempfile.NamedTemporaryFile() as handle:
        os.utime(handle.name, (time.time() + 3600,) * 2)
        assert file_age(handle.name, time.time()) == 0.0   # clock skew never reads negative


def test_session_ages_separates_own_logs_from_subagent_logs(tmp_path):
    root = tmp_path / "sessions"
    directory = root / session_dir_name("/home/u/proj")
    (directory / "subagents").mkdir(parents=True)
    own = directory / "2026-01-01T00-00-00_s-1.jsonl"
    own.write_text("{}\n")
    fresh = directory / "subagents" / "2026-01-01T00-10-00_sub.jsonl"
    fresh.write_text('{"type":"session"}\n'
                     '{"type":"custom","customType":"active_agent","data":{"name":"explorer"}}\n')
    stale = directory / "subagents" / "2025-12-31T00-00-00_old.jsonl"
    stale.write_text('{"type":"session"}\n')
    started = NOW - 3600.0
    os.utime(stale, (started - 900, started - 900))
    os.utime(fresh, (NOW - 10, NOW - 10))
    os.utime(own, (NOW - 5, NOW - 5))

    result = session_ages(root, "/home/u/proj", "s-1", started_ts=started, now=NOW)
    assert result["own"] == {own.name: 5.0}
    assert list(result["children"]) == [fresh.name]        # old subagent is outside the window
    assert result["names"] == {"explorer": 10.0}

    # An exact session path recorded by the bridge wins over directory matching, and
    # the subagents written next to it are still collected.  An early return used to
    # drop them, which turned a live subagent into a nested node without evidence.
    exact = session_ages(root, "/other/cwd", None, started_ts=started, now=NOW,
                         session_file=str(own))
    assert exact["own"] == {own.name: 5.0}
    assert list(exact["children"]) == [fresh.name] and exact["names"] == {"explorer": 10.0}
    # A path outside the sessions root is never trusted.
    escape = session_ages(root, None, None, now=NOW, session_file=str(tmp_path / "x.jsonl"))
    assert escape["own"] == {}


def test_roster_by_profile_buckets_only_matching_homes(tmp_path):
    home = tmp_path / "hermes"
    homes = {str(home): [10], str(home / "profiles" / "atlas"): [21, 20]}
    roster = roster_by_profile(home, ["default", "atlas", "ghost", "bad/name"], homes)
    assert roster == {"default": (10,), "atlas": (21, 20), "ghost": ()}


def test_tracker_caches_roster_scans_within_ttl():
    calls, clock = [], [0.0]
    tracker = ActivityTracker(clock=lambda: clock[0])

    def scan():
        calls.append(1)
        return {"tree": {}}

    tracker.roster(scan)
    clock[0] += 0.5
    tracker.roster(scan)
    clock[0] += 1.0
    tracker.roster(scan)
    assert len(calls) == 2


# --- growth tracking --------------------------------------------------------

def test_growth_is_a_diff_against_the_previous_scrape():
    tracker = ActivityTracker()
    key = {"pid": 101, "laddr": "a", "lport": 1, "raddr": "b", "rport": 2}
    assert tracker.growth([{**key, "bytes_received": 100}])[0]["growth"] is None
    assert tracker.growth([{**key, "bytes_received": 250}])[0]["growth"] == 150
    # A counter reset (new socket on the same tuple) is never read as growth.
    assert tracker.growth([{**key, "bytes_received": 50}])[0]["growth"] is None
    assert tracker.growth([{**key, "bytes_received": 60}])[0]["growth"] == 10


def test_growth_has_no_baseline_after_the_socket_vanishes_or_never_had_a_counter():
    tracker = ActivityTracker()
    key = {"pid": 1, "laddr": "a", "lport": 1, "raddr": "b", "rport": 2}
    tracker.growth([{**key, "bytes_received": 100}])
    assert tracker.growth([]) == []                       # baselines follow the scrape
    assert tracker.growth([{**key, "bytes_received": 10}])[0]["growth"] is None
    unmeasurable = tracker.growth([{**key, "bytes_received": None}])
    assert unmeasurable[0]["growth"] is None
    assert tracker.growth([{**key, "bytes_received": 999}])[0]["growth"] is None


# --- classification: the rule table ----------------------------------------

def test_generating_reports_stream_growth_toward_the_inference_endpoint():
    growing = classify(TREE, [100], streams=[stream(101, growth=2048)], job=facts(),
                       fallback_ts=(NOW - 1.0,))
    assert growing["state"] == "generating"
    assert growing["detail"] == "inference stream 10.0.0.5:8000 growing (+2048B since last scrape)"
    assert growing["since_ts"] == utc(T0 + 1)             # start of the process holding the socket
    assert growing["last_progress_ts"] == utc(NOW - 1.0)  # progress evidence, not job.updated_at

    unmeasurable = classify(TREE, [100], streams=[stream(101)], job=facts())
    assert unmeasurable["state"] == "generating" and unmeasurable["detail"].endswith(" open")
    idle = classify(TREE, [100], streams=[stream(101, growth=0)], job=facts())
    assert idle["state"] == "generating" and idle["detail"].endswith(" idle")


def test_an_idle_endpoint_stream_yields_to_local_work():
    """The endpoint socket stays open while a tool runs; the tool is the truth."""
    tree = {100: (1, T0, RUNNER), 101: (100, T0 + 1, PI),
            111: (100, T0 + 40, "git status --porcelain")}
    for record in (stream(101, growth=0), stream(101)):    # idle, then unmeasurable
        result = classify(tree, [100], streams=[record], job=facts(),
                          jsonl_ages={"s-1.jsonl": 500.0})
        assert result["state"] == "executing_command", record


def test_an_idle_endpoint_stream_yields_to_a_delegated_worker():
    tree = {**TREE, 102: (101, T0 + 50, "/usr/local/bin/pi --session sub")}
    result = classify(tree, [100], streams=[stream(101, growth=0)], job=facts())
    assert result["state"] == "waiting_subagent"
    assert [node["id"] for node in result["nested"]] == ["pid:102"]


def test_an_open_endpoint_stream_is_generating_when_nothing_else_runs():
    silent = {"job": facts(turns=False), "jsonl_ages": {"s-1.jsonl": 500.0}}
    idle = classify(TREE, [100], streams=[stream(101, growth=0)], **silent)
    assert (idle["state"], idle["detail"]) == ("generating",
                                               "inference stream 10.0.0.5:8000 idle")
    unknown = classify(TREE, [100], streams=[stream(101)], **silent)
    assert (unknown["state"], unknown["detail"]) == ("generating",
                                                     "inference stream 10.0.0.5:8000 open")


def test_endpoint_sockets_of_other_processes_are_not_mine():
    other = classify(TREE, [100], streams=[stream(999, growth=4096)], job=facts(),
                     jsonl_ages={"s-1.jsonl": 5.0})
    assert other["state"] == "processing_context"


def test_executing_command_names_the_child_and_its_start():
    tree = {100: (1, T0, RUNNER), 111: (100, T0 + 40, "git status --porcelain")}
    result = classify(tree, [100], job=facts(), jsonl_ages={"s-1.jsonl": 500.0})
    assert result["state"] == "executing_command"
    assert result["detail"] == "git status --porcelain"
    assert result["since_ts"] == utc(T0 + 40)


def test_waiting_subagent_recurses_into_live_pi_children():
    tree = {**TREE, 102: (101, T0 + 50, "/usr/local/bin/pi --session sub")}
    result = classify(tree, [100], streams=[stream(102, growth=10)], job=facts(),
                      subagent_names={"explorer": 12.0})
    assert result["state"] == "waiting_subagent"
    assert result["detail"] == "1 delegated worker(s)"
    assert result["since_ts"] == utc(T0 + 50)
    nested = result["nested"]
    assert set(nested[0]) == {"id", "name", "state", "detail", "since_ts",
                              "last_progress_ts", "nested"}
    assert nested[0]["id"] == "pid:102" and nested[0]["name"] == "explorer"
    assert nested[0]["state"] == "generating"


def test_nested_tree_reports_the_child_cap():
    tree = dict(TREE)
    for offset in range(10):
        tree[200 + offset] = (101, T0 + 50 + offset, "/usr/local/bin/pi --session sub")
    result = classify(tree, [100], job=facts(), jsonl_ages={"s-1.jsonl": 500.0})
    assert len(result["nested"]) == MAX_CHILDREN
    assert result["detail"] == (f"{MAX_CHILDREN} of 10 delegated worker(s) shown "
                                f"(depth 3, cap 8/48)")


def test_nested_tree_respects_the_total_node_budget():
    tree = dict(TREE)
    for child in range(8):                       # 8 subagents x 8 sub-subagents = 64 candidates
        tree[300 + child] = (101, T0 + child, "/usr/local/bin/pi --session sub")
        for grand in range(8):
            tree[400 + child * 8 + grand] = (300 + child, T0 + grand,
                                             "/usr/local/bin/pi --session subsub")
    result = classify(tree, [100], job=facts(), jsonl_ages={"s-1.jsonl": 500.0})

    def walk(entries):
        for entry in entries:
            yield entry
            yield from walk(entry["nested"])

    assert sum(1 for _ in walk(result["nested"])) == MAX_NESTED_TOTAL


def test_nested_recursion_stops_at_the_depth_cap():
    tree = dict(TREE)
    for offset in range(4):                      # 102 -> 103 -> 104 -> 105
        tree[102 + offset] = (101 if offset == 0 else 101 + offset, T0 + 50 + offset,
                              "/usr/local/bin/pi --session sub")
    result = classify(tree, [100], job=facts(), jsonl_ages={"s-1.jsonl": 500.0})
    assert [item["id"] for item in result["nested"]] == ["pid:102"]
    assert [item["id"] for item in result["nested"][0]["nested"]] == ["pid:103"]
    assert result["nested"][0]["nested"][0]["nested"] == []


def test_waiting_external_prefers_a_connecting_socket():
    tree = {100: (1, T0, PI)}
    result = classify(tree, [100], job=facts(),
                      streams=[stream(100, raddr="8.8.8.8", rport=443, state="ESTAB"),
                               stream(100, raddr="9.9.9.9", rport=443, state="SYN-SENT")],
                      jsonl_ages={"s-1.jsonl": 500.0})
    assert result["state"] == "waiting_external"
    assert result["detail"] == "connecting to 9.9.9.9:443"   # only SYN-SENT is a connection attempt
    both = classify(tree, [100], job=facts(turns=False),
                    streams=[stream(100, raddr="9.9.9.9", rport=443, state="SYN-SENT"),
                             stream(100, raddr="9.9.9.9", rport=8443, state="SYN-SENT")],
                    jsonl_ages={"s-1.jsonl": 500.0})
    assert both["detail"].endswith("(+1 more)")


def test_idle_socket_to_a_foreign_host_is_also_waiting_external():
    tree = {100: (1, T0, PI)}
    result = classify(tree, [100], job=facts(turns=False),
                      streams=[stream(100, raddr="140.82.112.4", rport=443)],
                      jsonl_ages={"s-1.jsonl": 500.0})
    assert result["state"] == "waiting_external" and result["detail"] == "140.82.112.4:443"


def test_an_open_turn_outranks_an_idle_foreign_socket():
    tree = {100: (1, T0, PI)}
    result = classify(tree, [100], job=facts(),
                      streams=[stream(100, raddr="140.82.112.4", rport=443)],
                      jsonl_ages={"s-1.jsonl": 500.0})
    assert result["state"] == "processing_context"


def test_loopback_sockets_are_not_external_waiters():
    tree = {100: (1, T0, PI)}
    for loopback in ("127.0.0.1", "::ffff:127.0.0.1"):
        result = classify(tree, [100], job=facts(turns=False),
                          streams=[stream(100, raddr=loopback, rport=9999)],
                          jsonl_ages={"s-1.jsonl": 500.0})
        assert result["state"] == "unknown", loopback
        assert result["detail"] == "no live activity evidence"


def test_queued_job_waits_for_an_inference_slot_even_before_a_process_exists():
    queued = job_facts(queued_document(), NOW, "pb-2")
    result = classify({}, [], job=queued)
    assert result["state"] == "waiting_inference_slot"
    assert result["detail"] == "queued for an inference slot (30.0s), class chat"
    assert result["since_ts"] == utc(NOW - 30.0)
    # A job that reached "running" but still reports a waiting queue is also slot-bound.
    blocked = job_facts(pi_job_document(queue_state="waiting"), NOW)
    assert classify({}, [], job=blocked)["state"] == "waiting_inference_slot"


def test_engine_queue_only_decides_jobs_with_silent_logs():
    waiting = {"running": 0, "waiting": 3, "kvCache": 0.4}
    silent = classify(TREE, [100], job=facts(turns=False), vllm=waiting,
                      jsonl_ages={"s-1.jsonl": 500.0})
    assert silent["state"] == "waiting_inference_slot"
    assert silent["detail"] == "3 request(s) waiting in the engine queue"
    busy_log = classify(TREE, [100], job=facts(), vllm=waiting, jsonl_ages={"s-1.jsonl": 5.0})
    assert busy_log["state"] == "processing_context"
    # Profiles are aggregates: the fleet-wide engine queue must not override them.
    profile = classify(TREE, [100], job=None, vllm=waiting, jsonl_ages={"agent.log": 500.0})
    assert profile["state"] == "unknown"


def test_processing_context_comes_from_a_fresh_log_or_an_open_turn():
    fresh_log = classify(TREE, [100], job=facts(watchdog_state="healthy", activity_age=500.0),
                         jsonl_ages={"s-1.jsonl": 3.0})
    assert fresh_log["state"] == "processing_context"
    assert fresh_log["detail"] == "s-1.jsonl updated 3.0s ago"
    assert fresh_log["last_progress_ts"] == utc(NOW - 3.0)
    open_turn = classify(TREE, [100], job=facts(), jsonl_ages={})
    assert open_turn["state"] == "processing_context"
    assert open_turn["detail"] == "turn is open, no inference stream"


def test_watchdog_stall_state_short_circuits_everything():
    for state in ("suspected_stall", "diagnosing", "recovering", "needs_attention"):
        stalled = classify(TREE, [100], job=facts(watchdog_state=state),
                           streams=[stream(101, growth=4096)], jsonl_ages={"s-1.jsonl": 1.0})
        assert stalled["state"] == "suspected_stall", state
        assert stalled["detail"] == f"bridge watchdog state {state}"


def test_silence_overlay_overrides_a_positive_rule():
    silent = classify(TREE, [100], job=facts(), streams=[stream(101, growth=4096)],
                      jsonl_ages={"s-1.jsonl": 700.0})
    assert silent["state"] == "suspected_stall"
    assert silent["detail"] == "no progress for 700.0s"
    assert silent["since_ts"] == silent["last_progress_ts"] == utc(NOW - 700.0)
    # A busy session log keeps a generating executor generating.
    alive = classify(TREE, [100], job=facts(), streams=[stream(101, growth=4096)],
                     jsonl_ages={"s-1.jsonl": 3.0})
    assert alive["state"] == "generating"
    # ... and a stall is never inferred for an executor with no progress evidence at all.
    blind = classify(TREE, [100], job=facts(activity_age=None), streams=[stream(101)],
                     jsonl_ages={})
    assert blind["state"] == "generating" and blind["last_progress_ts"] is None


def test_honest_unknowns_for_closed_jobs_and_missing_processes():
    closed = classify(TREE, [100], job=facts(status="completed"), streams=[stream(101)])
    assert closed["state"] == "unknown" and closed["detail"] == "job completed is not running"
    gone = classify({}, [], job=facts())
    assert gone["state"] == "unknown" and gone["detail"] == "no live process for this job"
    stranger = classify({999: (1, T0, "/usr/bin/other")}, [999], job=facts(turns=False),
                        jsonl_ages={"s-1.jsonl": 500.0})
    assert stranger["state"] == "unknown"
    assert stranger["detail"] == "no live activity evidence"


def test_profile_without_any_evidence_is_unknown():
    result = classify({}, [], job=None, own_pi=NO_PI)
    assert result["state"] == "unknown"
    assert result["detail"] == "no live activity evidence"
    assert result["since_ts"] is None


def test_profile_derives_activity_from_its_own_jobs_and_log():
    gateway = {100: (1, T0, "python3 -m hermes_gateway --profile atlas")}
    delegated = [{"job_id": "pb-9", "task": "fix the bridge",
                  "activity": {"state": "generating", "detail": "streaming", "since_ts": NOW,
                               "last_progress_ts": NOW, "nested": []}}]
    result = classify(gateway, [100], job=None, delegated=delegated, own_pi=NO_PI,
                      jsonl_ages={"agent.log": 500.0})
    assert result["state"] == "waiting_subagent" and result["detail"] == "1 open Pi job(s)"
    assert result["nested"][0]["id"] == "pi_job:pb-9"
    assert result["nested"][0]["state"] == "generating"

    quiet = classify(gateway, [100], job=None, jsonl_ages={"agent.log": 4.0}, own_pi=NO_PI)
    assert quiet["state"] == "processing_context"
    assert quiet["detail"] == "agent.log updated 4.0s ago"

    # A pi child under a profile is a subagent, never the profile's own process.
    with_pi = classify({**gateway, 102: (100, T0 + 2, "/usr/local/bin/pi --session sub")}, [100],
                       job=None, jsonl_ages={"agent.log": 500.0}, own_pi=NO_PI)
    assert with_pi["state"] == "waiting_subagent" and with_pi["nested"][0]["id"] == "pid:102"


# --- collect_activity: wiring, mutation, degradation -----------------------

class Config:
    def __init__(self, home):
        self.hermes_home = home
        self.pi_bridge_home = home / "state"
        self.pi_sessions = home / "sessions"
        self.vllm_origin = "http://10.0.0.5:8000/metrics"
        self.activity_fresh_s = 45
        self.activity_stall_s = 600


def job_record(**overrides):
    record = {"job_id": "pb-1", "profile": "atlas", "status": "running", "open": True,
              "task": "do the thing", "watchdog": {"state": "healthy"},
              "started_at": iso(NOW - 300), "updated_at": iso(NOW - 1)}
    record.update(overrides)
    return record


def documents(job_id):
    return queued_document() if job_id == "pb-2" else pi_job_document()


def fake_sources(**overrides):
    """Everything collect_activity reads, injected so no /proc or ss is touched."""
    defaults = {
        "scan": lambda: {"tree": dict(TREE), "homes": {}, "attribution": "ok"},
        "streams": lambda: [stream(101, growth=2048)],
        "fallback_streams": lambda pids: [],
        "job_document": documents,
        "job_log_age": lambda directory, now: None,
        "session_ages": lambda cwd, session_id, started_ts, now, session_file=None: {
            "own": {"s-1.jsonl": 5.0}, "children": {}, "names": {}},
        "worker_roster": lambda home, profiles, homes: {name: () for name in profiles},
        "profile_log_age": lambda name, now: 12.0,
    }
    defaults.update(overrides)
    return ActivitySources(**defaults)


def broken(*args, **kwargs):
    raise OSError("sandbox says no")


def test_collect_activity_stamps_records_in_place_and_reports_evidence(tmp_path):
    jobs = [job_record(updated_at=iso(NOW - 900)),
            job_record(job_id="pb-2", status="queued", open=True,
                       watchdog={}, updated_at=None, started_at=None)]
    agents = [{"key": "profile:atlas", "kind": "profile", "profile": "atlas"}]
    entry = collect_activity(Config(tmp_path), jobs, agents,
                             {"running": 1, "waiting": 0, "kvCache": 0.2}, NOW,
                             sources=fake_sources(
                                 job_document=lambda job_id: queued_document()
                                 if job_id == "pb-2" else pi_job_document(activity_age=600.0)))

    assert jobs[0]["activity"]["state"] == "generating"
    assert jobs[1]["activity"]["state"] == "waiting_inference_slot"
    assert agents[0]["activity"]["state"] == "waiting_subagent"
    assert agents[0]["activity"]["nested"][0]["id"] == "pi_job:pb-1"

    assert entry["id"] == "team-activity" and entry["status"] == "available"
    # Progress is the freshest live signal (the session log here); job.json's
    # updated_at is deliberately ignored because the watchdog rewrites it.
    assert jobs[0]["activity"]["last_progress_ts"] == utc(NOW - 5.0)
    assert "3 running executor(s)" in entry["detail"]
    assert "generating=1" in entry["detail"] and "waiting_inference_slot=1" in entry["detail"]
    assert "closed job(s) left unclassified" not in entry["detail"]
    assert entry["missing"] == [] and len(entry["limits"]) == 3
    assert len(entry["detail"]) <= 200
    assert json.dumps({"jobs": jobs, "agents": agents, "source": entry}, allow_nan=False)


def test_collect_activity_keeps_closed_jobs_out_of_the_tally(tmp_path):
    jobs = [job_record(status="completed", open=False)]
    entry = collect_activity(Config(tmp_path), jobs, [], {}, NOW,
                             sources=fake_sources(streams=lambda: [],
                                                  job_document=lambda job_id: pi_job_document(
                                                      status="completed")))
    assert jobs[0]["activity"]["state"] == "unknown"
    assert "0 running executor(s): nothing open" in entry["detail"]
    assert "1 closed job(s) left unclassified" in entry["detail"]


def test_collect_activity_degrades_instead_of_raising_when_nothing_is_readable(tmp_path):
    jobs = [job_record()]
    agents = [{"key": "profile:atlas", "kind": "profile", "profile": "atlas"}]
    entry = collect_activity(Config(tmp_path), jobs, agents, None, NOW,
                             sources=fake_sources(scan=broken, streams=broken,
                                                  fallback_streams=broken, job_document=broken,
                                                  session_ages=broken, profile_log_age=broken,
                                                  worker_roster=None))
    assert entry["status"] == "unavailable"
    assert any("process tree" in item for item in entry["missing"])
    assert any("socket attribution" in item for item in entry["missing"])
    assert any("vLLM metrics" in item for item in entry["missing"])
    assert len(entry["missing"]) <= 6
    assert jobs[0]["activity"]["state"] == "unknown"
    assert agents[0]["activity"]["state"] == "unknown"


def test_collect_activity_reports_the_proc_net_fallback(tmp_path):
    unattributed = [{"state": "ESTAB", "laddr": "10.0.0.1", "lport": 1, "raddr": "10.0.0.5",
                     "rport": 8000, "pid": 101, "ino": 5, "bytes_received": None}]

    def no_ss():
        raise OSError("ss: netlink dump failure: Operation not permitted")

    jobs = [job_record()]
    entry = collect_activity(Config(tmp_path), jobs, [], {}, NOW,
                             sources=fake_sources(streams=no_ss,
                                                  fallback_streams=lambda pids: unattributed))
    assert entry["status"] == "partial"
    assert any("/proc/net" in item for item in entry["missing"])
    assert jobs[0]["activity"]["state"] == "generating"   # ownership survived the fallback


def test_ss_records_without_owners_fall_back_to_proc_net_owners(tmp_path):
    """PrivateUsers hides ss's pid=; /proc/net plus fd inodes still know owners."""
    orphaned = {key: value for key, value in stream(101, growth=1024).items() if key != "pid"}
    owned = [stream(101, growth=1024)]
    jobs = [job_record()]
    entry = collect_activity(Config(tmp_path), jobs, [], {"running": 1}, NOW,
                             sources=fake_sources(streams=lambda: [orphaned],
                                                  fallback_streams=lambda pids: owned))
    assert jobs[0]["activity"]["state"] == "generating"
    assert jobs[0]["activity"]["detail"].startswith("inference stream 10.0.0.5:8000")
    assert any("/proc/net fallback" in item for item in entry["missing"])


def test_sockets_without_any_owners_are_reported_not_guessed(tmp_path):
    """No owner anywhere: the stream is not blamed on the closest executor."""
    orphaned = {key: value for key, value in stream(101, growth=1024).items() if key != "pid"}

    def no_proc_net(pids):
        raise OSError("fd scan is blocked")

    jobs = [job_record()]
    entry = collect_activity(Config(tmp_path), jobs, [], {}, NOW,
                             sources=fake_sources(streams=lambda: [orphaned],
                                                  fallback_streams=no_proc_net))
    assert jobs[0]["activity"]["state"] != "generating"
    assert any("without owners" in item for item in entry["missing"])


def test_unattributable_profiles_report_the_reason_that_actually_applied(tmp_path):
    """"environ denied" and "environ readable but nothing matched" are different."""
    profile = {"kind": "profile", "profile": "atlas", "state": "unknown"}

    def partial():
        return {"tree": dict(TREE), "homes": {"/somewhere/else": [7]}, "attribution": "partial"}

    def blocked():
        return {"tree": dict(TREE), "homes": {}, "attribution": "blocked"}

    partial_entry = collect_activity(Config(tmp_path), [], [profile], {}, NOW,
                                     sources=fake_sources(scan=partial))
    assert any("no worker family matched a profile HERMES_HOME" in item
               for item in partial_entry["missing"])

    blocked_entry = collect_activity(Config(tmp_path), [], [profile], {}, NOW,
                                     sources=fake_sources(scan=blocked))
    assert any("environ read was denied" in item for item in blocked_entry["missing"])


def test_collect_activity_reports_a_process_tree_it_cannot_read(tmp_path):
    entry = collect_activity(Config(tmp_path), [job_record()], [], {}, NOW,
                             sources=fake_sources(streams=lambda: [],
                                                  scan=lambda: {"tree": {}, "homes": {},
                                                                "attribution": "unavailable"}))
    assert entry["status"] == "unavailable"
    assert any("process tree" in item for item in entry["missing"])


def test_collect_activity_survives_half_broken_evidence(tmp_path):
    """A reader that fails on its own must not take the rest of the panel down."""
    def refused(*args, **kwargs):
        raise ValueError("refused")

    jobs = [job_record()]
    entry = collect_activity(Config(tmp_path), jobs, [{"kind": "profile", "profile": "atlas"}],
                             {}, NOW,
                             sources=fake_sources(job_document=refused, session_ages=refused,
                                                  profile_log_age=refused,
                                                  job_log_age=lambda job_id, now: 3.0))
    assert jobs[0]["activity"]["state"] == "unknown"    # no document, no roots, no logs
    assert any("job.json" in item for item in entry["missing"])
    assert entry["status"] == "partial"


def test_collect_activity_uses_the_bridge_runner_log_as_progress(tmp_path):
    """A job whose session log is quiet but whose runner.log moved is not stalled."""
    jobs = [job_record()]
    collect_activity(Config(tmp_path), jobs, [], {}, NOW,
                     sources=fake_sources(streams=lambda: [], session_ages=lambda *a: {
                         "own": {"s-1.jsonl": 700.0}, "children": {}, "names": {}},
                         job_log_age=lambda job_id, now: 2.0))
    assert jobs[0]["activity"]["state"] == "processing_context"
    assert jobs[0]["activity"]["detail"] == "runner.log updated 2.0s ago"
