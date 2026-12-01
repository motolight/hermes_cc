"""Snapshot v3: the tree of who owns what, typed graph edges, card history, budget order.

The v2 tests fix what an existing consumer sees; the tests here fix what v3 adds and
the rules that make it trustworthy: an edge only between things the reader holds, a
parent only where a source witnessed one, an age only where there is evidence for it,
and a byte budget that spends itself on the sources before the card preview.
"""
import json
import re
import time

from conftest import iso, make_board, write_job
from test_server_http import fetch, start_server

import server
import taskhistory
import team

# A fixed moment keeps every age in these tests an exact number.
NOW = 1_800_000_000.0

EDGE_FIELDS = {"from", "to", "kind", "type", "active", "at", "task_id", "detail"}
ENTRY_FIELDS = {"at", "kind", "actor", "target", "text", "source", "active", "ref"}
# The names v2 was allowed to use; a v3 mirror may not invent a sixth one.
V2_TYPES = {"handoff", "dm", "pi_job", "delegate"}
# The only shapes an endpoint of edges[] may take: a profile node, a card, a job, a wake
# recipient, or the human.
ENDPOINT_SHAPE = re.compile(
    r"(?:profile:[A-Za-z0-9][A-Za-z0-9._-]{0,63}|card:[A-Za-z0-9._-]{1,64}:[^:\s]{1,80}"
    r"|pi_job:[A-Za-z0-9][A-Za-z0-9._:-]{0,80}|wake:[A-Za-z0-9][A-Za-z0-9._-]{0,63}|user)")


# ---------------------------------------------------------------- graph edges

def graph_case():
    tasks = [{"id": "dept-x:t_1", "status": "running", "assignee": "atlas", "createdBy": "lead",
              "updatedAt": iso(NOW - 60),
              "comments": [{"author": "pixel", "body": "@atlas need the report", "ts": iso(NOW - 30)},
                           {"author": "atlas", "body": "[bind self]", "ts": iso(NOW - 40)}]}]
    jobs = [{"job_id": "pb-1", "profile": "atlas", "status": "running", "open": True,
             "created_at": iso(NOW - 300), "updated_at": iso(NOW - 10),
             "board": "dept-x", "task": "t_1", "wake_delivered": True, "wake_at": iso(NOW - 10)}]
    events = [{"kind": "message_agent", "profile": "pixel", "target": "atlas", "at": iso(NOW - 5)}]
    roster = ["lead", "atlas", "pixel"]
    return tasks, jobs, events, roster


def test_graph_edges_v3_contract():
    tasks, jobs, events, roster = graph_case()
    edges = team.graph_edges(tasks, jobs, events, roster, NOW)
    assert edges, "the case above states relations"
    assert all(set(edge) == EDGE_FIELDS for edge in edges)
    assert all(edge["kind"] in team.EDGE_KINDS for edge in edges)
    # Every mirror is a v2 name, except the one v2 never had: a wake runs from a job to
    # the person it woke, and the only job-shaped v2 name ran the other way.
    assert all(edge["type"] in V2_TYPES if edge["kind"] != "wake" else edge["type"] is None
               for edge in edges)
    assert any(edge["kind"] == "wake" for edge in edges), "the case above has a wake"
    assert all(edge["kind"] == "task" or edge["type"] == team.LEGACY_EDGE_TYPES[edge["kind"]]
               for edge in edges)
    assert all(edge["from"] != edge["to"] for edge in edges)
    assert all(isinstance(edge["active"], bool) for edge in edges)
    assert edges == sorted(edges, key=lambda edge: edge["at"] or "", reverse=True)
    kinds = {(edge["from"], edge["to"], edge["kind"], edge["type"]) for edge in edges}
    # A person is an endpoint by the id of the node that draws them, so every end of
    # every edge is either an id in agents[] or a reference into tasks[] / pi_jobs[].
    assert {("profile:lead", "card:dept-x:t_1", "task", "delegate"),
            ("profile:atlas", "pi_job:pb-1", "delegate", "pi_job"),
            ("pi_job:pb-1", "profile:atlas", "wake", None),
            ("profile:pixel", "profile:atlas", "message", "dm")} <= kinds
    assert all(edge["from"] == "user" or edge["from"].startswith(("profile:", "card:", "pi_job:"))
               for edge in edges)


def test_graph_edges_name_people_by_node_id_and_invent_no_nobody():
    # A card the board's automation created has no person to name: the fact stays on the
    # card (tasks[].createdBy), and no edge is drawn to a node that does not exist.
    task = {"id": "dept-x:t_1", "status": "running", "assignee": "atlas",
            "createdBy": "auto-decomposer", "updatedAt": iso(NOW - 60)}
    assert team.graph_edges([task], [], [], ["atlas"], NOW) == []
    # With a roster that knows the creator, the same card does draw its delegation.
    edges = team.graph_edges([task], [], [], ["atlas", "auto-decomposer"], NOW)
    assert [(edge["from"], edge["to"]) for edge in edges] == [
        ("profile:auto-decomposer", "card:dept-x:t_1")]


def test_graph_edges_mirror_is_part_of_the_edges_identity():
    # Handing a card over was both a delegation and a bind-handoff in v2, which drew two
    # lines for it; a mirror that collapsed them would silently delete one.
    task = {"id": "dept-x:t_1", "status": "running", "assignee": "atlas", "createdBy": "lead",
            "updatedAt": iso(NOW - 60),
            "comments": [{"author": "lead", "body": "[bind atlas]", "ts": iso(NOW - 50)}]}
    edges = team.graph_edges([task], [], [], ["lead", "atlas"], NOW)
    to_card = [edge for edge in edges if edge["to"] == "card:dept-x:t_1"
               and edge["from"] == "profile:lead"]
    assert {(edge["kind"], edge["type"]) for edge in to_card} == {("task", "delegate"),
                                                                  ("task", "handoff")}


def test_graph_edges_deduplicate_the_same_relation_from_two_sources():
    # The comment mentions atlas and the comms event records the same message: one line.
    tasks, jobs, events, roster = graph_case()
    edges = team.graph_edges(tasks, jobs, events, roster, NOW)
    assert len([edge for edge in edges if edge["kind"] == "message"
                and edge["from"] == "profile:pixel" and edge["to"] == "profile:atlas"]) == 1


def test_graph_edges_only_limit_relations_between_people():
    tasks, jobs, events, _roster = graph_case()
    # Nobody named "ghost" has a node, so the mention and the comms event draw nothing,
    # while the card, the job and the delegation stay: their ends are drawn.
    tasks[0]["comments"].append({"author": "pixel", "body": "@ghost look here", "ts": iso(NOW - 20)})
    events.append({"kind": "message_agent", "profile": "atlas", "target": "ghost", "at": iso(NOW - 4)})
    edges = team.graph_edges(tasks, jobs, events, ["lead", "atlas", "pixel"], NOW)
    assert not [edge for edge in edges if "ghost" in (edge["from"], edge["to"])]
    assert [edge for edge in edges if edge["kind"] == "delegate"]
    # Without a roster the caller asked for the raw graph, so nothing is limited.
    assert any(edge["to"] == "profile:ghost"
               for edge in team.graph_edges(tasks, jobs, events, None, NOW))


def test_graph_edges_active_means_live_now():
    tasks, jobs, events, roster = graph_case()
    fresh = team.graph_edges(tasks, jobs, events, roster, NOW)
    by_key = {(edge["from"], edge["to"], edge["kind"]): edge for edge in fresh}
    assert by_key[("profile:lead", "card:dept-x:t_1", "task")]["active"] is True
    assert by_key[("profile:atlas", "pi_job:pb-1", "delegate")]["active"] is True
    assert by_key[("pi_job:pb-1", "profile:atlas", "wake")]["active"] is True
    assert by_key[("profile:pixel", "profile:atlas", "message")]["active"] is True

    # A day later the comment is history, the card is done, the job is closed and the
    # wake only ever reached the gateway: nothing is live, the lines stay.
    stale_card = dict(tasks[0], status="done")
    closed = [dict(jobs[0], open=False, wake_delivered=False, wake_routed="gateway:telegram")]
    later = team.graph_edges([stale_card], closed, events, roster, NOW + 90_000)
    assert all(edge["active"] is False for edge in later)
    relation = lambda items: {(edge["from"], edge["to"], edge["kind"]) for edge in items}
    assert relation(later) == relation(fresh), "age changes a line's colour, not its existence"


def test_graph_edges_user_delegations_survive_without_a_profile_node():
    # A card written by the human in the board UI is delegated work; "user" is drawable
    # even though no roster contains it.
    task = {"id": "dept-x:t_1", "status": "todo", "assignee": "atlas", "createdBy": "user",
            "updatedAt": iso(NOW - 60)}
    edges = team.graph_edges([task], [], [], ["atlas"], NOW)
    assert [(edge["from"], edge["to"], edge["type"]) for edge in edges] == [
        ("user", "card:dept-x:t_1", "delegate")]


def test_graph_edges_are_capped_and_endpoints_are_well_formed():
    tasks = [{"id": f"b:t{i}", "status": "running", "assignee": "atlas", "createdBy": "lead",
              "updatedAt": iso(NOW - i)} for i in range(500)]
    tasks.append({"id": "dept-x:t_bad", "status": "running", "assignee": "bad name!",
                  "createdBy": "lead", "updatedAt": iso(NOW)})
    jobs = [{"job_id": f"pb-{i}", "profile": "atlas", "open": True, "created_at": iso(NOW - i)}
            for i in range(300)]
    edges = team.graph_edges(tasks, jobs, [], ["lead", "atlas"], NOW)
    assert len(edges) <= team.MAX_EDGES
    assert all("bad name!" not in (edge["from"], edge["to"]) for edge in edges)
    assert all(edge["from"] != edge["to"] for edge in edges)
    assert all(edge["task_id"] is None or team.NODE_REF.fullmatch(edge["task_id"]) for edge in edges)


def test_derive_edges_is_a_projection_of_graph_edges():
    tasks, jobs, events, roster = graph_case()
    full = team.graph_edges(tasks, jobs, events, roster, NOW)
    legacy = team.derive_edges(tasks, jobs, events)
    assert all(set(edge) == {"from", "to", "type"} for edge in legacy)
    # The v2 view is the named part of the graph, in the spelling v2 used for people.
    assert {(edge["from"], edge["to"], edge["type"]) for edge in legacy} == \
           {(team.v2_endpoint(edge["from"]), team.v2_endpoint(edge["to"]), edge["type"])
            for edge in full if edge["type"] is not None}
    assert not [edge for edge in legacy if edge["type"] is None]
    assert not any(edge["from"].startswith("profile:") for edge in legacy), \
        "v2 named a person by name, and that is what its consumers keyed on"
    assert [edge for edge in full if edge["kind"] == "wake"], "a wake is left out on purpose"


def test_live_edges_requires_both_ends_to_be_drawable():
    edges = [{"from": "profile:atlas", "to": "card:dept-x:t_1"},   # a person, by node id
             {"from": "user", "to": "card:dept-x:t_gone"},         # the card was trimmed
             {"from": "lead", "to": "card:dept-x:t_1"},            # a bare name still is one
             {"from": "pi_job:pb-1", "to": "wake:atlas"},          # the wake form reads too
             {"from": "hermes:s1", "to": "profile:atlas"},         # any node the body holds
             {"from": "pi_job:pb-9", "to": "card:dept-x:t_1"},     # a job this body dropped
             {"from": "not a name", "to": "card:dept-x:t_1"},      # not a person's name either
             {"from": "profile:not a name", "to": "card:dept-x:t_1"},   # nor spelled as one
             {"from": "card:dept-x:t_2", "to": "card:dept-x:t_1"}]  # a card that is not here
    kept = team.live_edges(edges, {"pi_job:pb-1", "hermes:s1"}, {"dept-x:t_1"})
    assert [edge["from"] for edge in kept] == [
        "profile:atlas", "lead", "pi_job:pb-1", "hermes:s1"]
    assert team.live_edges(None, set(), set()) == []


# ---------------------------------------------------------------- the tree

def tree_agents():
    return [{"id": "profile:default", "kind": "profile", "profile": "default"},
            {"id": "profile:atlas", "kind": "profile", "profile": "atlas"},
            {"id": "hermes:s1", "kind": "hermes", "profile": "atlas"},
            {"id": "pi:aa", "kind": "pi", "profile": "atlas", "jobId": "pb-1"},
            {"id": "pi:aa:call7", "kind": "subagent", "profile": "atlas", "name": "explorer",
             "status": "completed", "updatedAt": iso(NOW - 30), "active": False}]


def test_apply_hierarchy_hangs_every_node_on_a_witnessed_parent():
    agents, runs = tree_agents(), []
    jobs = [{"job_id": "pb-1", "profile": "atlas", "status": "running", "open": True,
             "updated_at": iso(NOW - 10), "created_at": iso(NOW - 300),
             "board": "dept-x", "task": "t_1", "activity": None}]
    added = team.apply_hierarchy(agents, jobs, [*agents, *runs], NOW)

    by_id = {node["id"]: node for node in agents}
    assert by_id["profile:default"]["parent"] is None and by_id["profile:default"]["depth"] == 0
    assert by_id["profile:atlas"]["parent"] == "profile:default" and by_id["profile:atlas"]["depth"] == 1
    # The job node is the one node the pass adds, hung under its originating profile.
    assert [node["id"] for node in added] == ["pi_job:pb-1"]
    job = by_id["pi_job:pb-1"]
    assert (job["kind"], job["parent"], job["depth"], job["task"], job["active"]) == \
           ("pi_job", "profile:atlas", 2, "dept-x:t_1", True)
    # A live Pi session and the bridge's record of it are one relation: the session sits
    # under the job, and the subagent under the same job, not under the session prefix.
    assert by_id["pi:aa"]["parent"] == "pi_job:pb-1" and by_id["pi:aa"]["depth"] == 3
    assert by_id["pi:aa:call7"]["parent"] == "pi_job:pb-1" and by_id["pi:aa:call7"]["depth"] == 3
    # A session-shaped node whose source names no parent stays a root.
    assert by_id["hermes:s1"]["parent"] == "profile:atlas" and by_id["hermes:s1"]["depth"] == 2


def test_apply_hierarchy_leaves_orphan_subagents_out():
    # Without the job that spawned it, a subagent id says nothing; a root subagent would
    # be a line the sources never drew.
    agents = tree_agents()[:2]
    live = [{"id": "pi:zz:call1", "kind": "subagent", "profile": "atlas",
             "updatedAt": iso(NOW), "active": True}]
    assert team.apply_hierarchy(agents, [], live, NOW) == []
    assert "pi:zz:call1" not in {node["id"] for node in agents}


def test_a_subagent_hangs_on_the_job_its_record_names():
    # The Pi collector names a subagent after its own transcript, not after the job that
    # spawned it, so the join is the jobId the node carries and never a shared prefix.
    jobs = [{"job_id": "pb-20261129T101014Z-9be774", "profile": "atlas", "status": "running",
             "open": True, "updated_at": iso(NOW), "created_at": iso(NOW - 100)}]
    agents = tree_agents()[:2]
    live = [{"id": "subagent:" + "a" * 24, "kind": "subagent", "profile": "atlas",
             "jobId": "pb-20261129T101014Z-9be774", "status": "completed",
             "updatedAt": iso(NOW - 5), "active": False}]
    added = team.apply_hierarchy(agents, jobs, live, NOW)
    node = next(item for item in added if item["kind"] == "subagent")
    assert (node["parent"], node["depth"], node["jobId"]) == (
        "pi_job:pb-20261129T101014Z-9be774", 3, "pb-20261129T101014Z-9be774")
    # The job node itself carries the same id, so a reader joins the two without parsing.
    job_node = next(item for item in added if item["kind"] == "pi_job")
    assert (job_node["id"], job_node["jobId"], job_node["profile"]) == (
        "pi_job:pb-20261129T101014Z-9be774", "pb-20261129T101014Z-9be774", "atlas")


def test_resolve_job_owners_asks_the_board_then_the_session():
    card = {"id": "dept-hcc:t_1", "comments": [
        # The marker names the job in its own job-id position: that profile delegated it.
        {"author": "atlas", "body": "[bind делегирован pb-20261124T001626Z-ac9aa1 turn=1]"},
        # A prose mention of another job is not a claim of ownership over it.
        {"author": "pixel", "body": "see pb-20261129T101014Z-9be774 for the earlier attempt"},
    ]}
    jobs = [{"job_id": "pb-20261124T001626Z-ac9aa1", "profile": None, "status": "cancelled"},
            {"job_id": "pb-20261129T101014Z-9be774", "profile": None, "status": "cancelled"},
            {"job_id": "pb-20261130T073251Z-c4b3bf", "profile": "titan",
             "profile_source": "bridge", "status": "running"}]
    live = [{"id": "pi:aa", "kind": "pi", "profile": "pixel", "jobId": "pb-20261129T101014Z-9be774",
             "updatedAt": iso(NOW - 10)}]
    team.resolve_job_owners(jobs, [card], live)

    by_id = {job["job_id"]: job for job in jobs}
    marker = by_id["pb-20261124T001626Z-ac9aa1"]
    assert (marker["profile"], marker["profile_source"]) == ("atlas", "kanban")
    # The session witness owns the job the Pi collector resolved it for.
    session = by_id["pb-20261129T101014Z-9be774"]
    assert (session["profile"], session["profile_source"]) == ("pixel", "session")
    # A job the bridge already spoke about is left exactly as it was recorded.
    stated = by_id["pb-20261130T073251Z-c4b3bf"]
    assert (stated["profile"], stated["profile_source"]) == ("titan", "bridge")

    # A node that names the session and not the job is a witness too: the job record
    # stores the transcript path while the node stores the session id, and both spell
    # one uuid in different cases.  A node from another session says nothing about it.
    path = {"job_id": "pb-session", "profile": None,
            "session": "/x/2026-11-24T00-16-26-0C0C8E9B-9D21-463D-92F4-1695C3B4579F.jsonl"}
    team.resolve_job_owners([path], [], [
        {"id": "pi:1", "kind": "pi", "profile": "pixel", "session": "other-session"},
        {"id": "pi:2", "kind": "pi", "profile": "nobody",
         "session": "ffffffff-0000-0000-0000-000000000000"},
        {"id": "pi:3", "kind": "pi", "profile": "pixel",
         "session": "0c0c8e9b-9d21-463d-92f4-1695c3b4579f", "updatedAt": iso(NOW - 10)},
    ])
    assert (path["profile"], path["profile_source"]) == ("pixel", "session")

def test_resolve_job_owners_leaves_an_unwitnessed_job_root():
    # A job launched from the Pi web chat records no profile in origin, no card comment
    # names it and no session of this snapshot ran it: it is a root, and it says so.
    jobs = [{"job_id": "pb-20261129T101014Z-9be774", "profile": None, "profile_source": None}]
    team.resolve_job_owners(jobs, [{"id": "b:t", "comments": [
        {"author": "atlas", "body": "[bind готово pb-20261124T001626Z-ac9aa1]"}]}], [])
    assert jobs[0]["profile"] is None and jobs[0]["profile_source"] is None
    # A marker whose author is not a person's name attributes nothing either.
    team.resolve_job_owners(jobs, [{"id": "b:t", "comments": [
        {"author": "sk-secrettoken", "body": "[bind delegate pb-20261129T101014Z-9be774]"}]}], [])
    assert jobs[0]["profile"] is None


def test_apply_hierarchy_caps_subagents_per_job_newest_first():
    jobs = [{"job_id": "pb-1", "profile": "atlas", "status": "running", "open": True,
             "updated_at": iso(NOW), "created_at": iso(NOW - 100)}]
    agents = tree_agents()[:2]
    live = [{"id": f"pi_job:pb-1:call{i}", "kind": "subagent", "profile": "atlas",
             "status": "completed", "updatedAt": iso(NOW - i), "active": False}
            for i in range(team.MAX_SUBAGENTS_PER_JOB + 4)]
    added = team.apply_hierarchy(agents, jobs, live, NOW)
    subagents = [node for node in added if node["kind"] == "subagent"]
    assert len(subagents) == team.MAX_SUBAGENTS_PER_JOB
    assert {node["id"] for node in subagents} == \
           {f"pi_job:pb-1:call{i}" for i in range(team.MAX_SUBAGENTS_PER_JOB)}
    assert all(node["parent"] == "pi_job:pb-1" and node["depth"] == 3 for node in subagents)


def test_apply_hierarchy_survives_a_parent_chain_that_never_ends():
    # Cannot be produced by the rules above, but a snapshot must never hang on one.
    agents = [{"id": "a:b", "kind": "hermes", "profile": "atlas", "parent": "a", "depth": 0},
              {"id": "a", "kind": "hermes", "profile": "atlas", "parent": "a:b", "depth": 0}]
    team.apply_hierarchy(agents, [], [], NOW)
    assert all(node["depth"] <= team.MAX_PARENT_CHAIN for node in agents)


# ---------------------------------------------------------------- node lifecycle

def test_stamp_lifecycle_reads_the_activity_evidence():
    node = {"id": "profile:atlas", "kind": "profile", "state": "working",
            "activity": {"state": "working", "since_ts": iso(NOW - 300),
                         "last_progress_ts": iso(NOW - 20)}}
    team.stamp_lifecycle(node, NOW)
    assert node["state_since"] == iso(NOW - 300) and node["state_duration_s"] == 300
    assert node["last_progress_at"] == iso(NOW - 20) and node["last_progress_age_s"] == 20

    blank = {"id": "profile:bob", "kind": "profile", "state": "unknown"}
    team.stamp_lifecycle(blank, NOW)
    assert [blank[key] for key in ("state_since", "state_duration_s",
                                   "last_progress_at", "last_progress_age_s")] == [None] * 4

    # A source clock ahead of the snapshot moment reads as "just now", never as -500 s,
    # and an unparseable stamp is dropped instead of guessed.
    ahead = {"id": "x", "activity": {"since_ts": iso(NOW + 500), "last_progress_ts": "yesterday"}}
    team.stamp_lifecycle(ahead, NOW)
    assert ahead["state_duration_s"] == 0 and ahead["last_progress_at"] is None
    assert ahead["last_progress_age_s"] is None


def test_sync_activity_mirrors_the_job_evidence_onto_its_node():
    job = {"job_id": "pb-1", "profile": "atlas",
           "activity": {"state": "waiting", "since_ts": iso(NOW - 100),
                        "last_progress_ts": iso(NOW - 5)}}
    node = team.pi_job_node({"job_id": "pb-1", "profile": "atlas", "status": "running",
                             "open": True, "updated_at": iso(NOW)}, "profile:atlas", NOW)
    profile = {"id": "profile:atlas", "kind": "profile", "state": "waiting_pi"}
    team.sync_activity([node, profile], [job], NOW)
    assert node["activity"]["state"] == "waiting"
    assert node["state_duration_s"] == 100 and node["last_progress_age_s"] == 5
    assert profile["state_since"] is None and profile["state_duration_s"] is None

    # A node the collectors brought in and the activity pass said nothing about still
    # answers the question, with null: the field is always there, the evidence is not.
    live = {"id": "pi:aa", "kind": "pi", "profile": "atlas", "status": "running"}
    working = {"id": "pi:bb", "kind": "pi", "profile": "atlas",
               "activity": {"since_ts": iso(NOW - 40), "last_progress_ts": iso(NOW - 2)}}
    team.sync_activity([live, working], [], NOW)
    assert [live[key] for key in ("state_since", "state_duration_s",
                                  "last_progress_at", "last_progress_age_s")] == [None] * 4
    assert working["state_since"] == iso(NOW - 40) and working["last_progress_age_s"] == 2


# ---------------------------------------------------------------- card history

def history_home(tmp_path):
    home = tmp_path / "hermes"
    make_board(home / "kanban" / "boards", "dept-x",
               tasks=[("t_run", "Build the graph", "atlas", "running",
                       NOW - 900, NOW - 800, NOW - 60, None, "lead")],
               comments=[("t_run", "lead", "[bind atlas pid 12]", NOW - 700),
                         ("t_run", "atlas", "[bind готово pb-1] report is /home/hermes/out/r.md",
                          NOW - 100)],
               events=[("t_run", "created", NOW - 900), ("t_run", "heartbeat", NOW - 500),
                       ("t_run", "claimed", NOW - 800), ("t_run", "blocked", NOW - 400),
                       ("t_run", "commented", NOW - 100)])
    bridge = tmp_path / "pi-bridge"
    write_job(bridge, "pb-1", {"job_id": "pb-1", "status": "running",
                               "created_at": NOW - 600, "updated_at": NOW - 90,
                               "task": "work on [kanban:dept-x/t_run]",
                               "origin": {"profile": "atlas"}, "queue": {"queued_at": NOW - 600},
                               "wake": {"routed": "gateway:telegram", "delivered": True},
                               "delivery": {"attempted": True}, "watchdog": {},
                               "feedbacks": [{"at": NOW - 200, "text": "add the depth field"}]},
                NOW - 90)
    # taskhistory reads the same directory the sidecar does: the job records, not their parent.
    return home, bridge / "jobs"


def test_history_reference_and_entry_guards():
    assert taskhistory.reference("dept-x", "t_1") == "dept-x:t_1"
    assert taskhistory.reference("bad board", "t_1") is None
    assert taskhistory.reference("dept-x", "../etc") is None
    assert taskhistory.job_reference({"task": "x [kanban:b/t]"}) == ("b", "t")
    assert taskhistory.job_reference({"task_preview": "[kanban:b/t] y", "task": "nothing"}) == ("b", "t")
    assert taskhistory.job_reference({"task": "no label"}) == (None, None)
    assert taskhistory.job_reference("not a document") == (None, None)

    item = taskhistory.entry(iso(NOW), "comment", actor="atlas", target="lead",
                             text="look at sk-secret-here\nplease", source="kanban",
                             active=1, ref="dept-x:t_1#c7")
    assert set(item) == ENTRY_FIELDS and item["active"] is True
    assert item["actor"] == "atlas" and item["ref"] == "dept-x:t_1#c7"
    assert "\n" in (item["text"] or "")
    assert "sk-secret-here" not in item["text"]
    # A reference or an actor shaped like a secret never reaches the graph.
    hostile = taskhistory.entry(iso(NOW), "comment", actor="sk-secret", source="kanban",
                                active=False, ref="token=abc")
    assert hostile["actor"] is None and hostile["ref"] is None


def test_task_history_merges_the_board_and_the_bridge(tmp_path):
    home, bridge = history_home(tmp_path)
    deadline = time.monotonic() + 5
    payload, reason = taskhistory.task_history(home, bridge, "dept-x", "t_run", NOW, deadline)
    assert reason == "ok"
    assert set(payload) == {"board", "task_id", "task", "title", "status", "assignee",
                            "entries", "count", "truncated", "stats", "next_cursor", "source_limits"}
    assert (payload["board"], payload["task_id"], payload["task"], payload["status"]) == \
           ("dept-x", "t_run", "dept-x:t_run", "running")
    assert payload["count"] == len(payload["entries"]) > 0
    assert payload["truncated"] is False
    assert all(set(entry) == ENTRY_FIELDS for entry in payload["entries"])
    assert [entry["at"] for entry in payload["entries"]] == \
           sorted(entry["at"] for entry in payload["entries"])
    kinds = [entry["kind"] for entry in payload["entries"]]
    assert {"created", "claimed", "delegate", "result", "status", "job", "wake", "rework"} <= set(kinds)
    assert "heartbeat" not in kinds, "liveness pings are not history"
    assert len({(entry["at"], entry["kind"]) for entry in payload["entries"]}) == payload["count"], \
        "the task row and the event table state one beginning, not two"
    result = next(entry for entry in payload["entries"] if entry["kind"] == "result")
    assert (result["source"], result["ref"]) == ("kanban", "dept-x:t_run#c2")
    # A callback's body is its result, with the paths it names kept out of the response.
    assert "report is" in result["text"] and "/home/hermes" not in result["text"]
    rework = next(entry for entry in payload["entries"] if entry["kind"] == "rework")
    assert (rework["source"], rework["target"], rework["text"]) == \
           ("bridge", "pb-1", "add the depth field")
    # One comment is one entry: the bodyless "commented" event does not duplicate the row.
    assert len([entry["ref"] for entry in payload["entries"] if "#c" in (entry["ref"] or "")]) == 2
    assert payload["stats"] == {"assembled": 8, "noise": 0, "jobs": 1,
                                "events": 3, "comments": 2}


def test_task_history_names_what_is_missing(tmp_path):
    home, bridge = history_home(tmp_path)
    deadline = time.monotonic() + 5
    assert taskhistory.task_history(home, bridge, "dept-zz", "t_run", NOW, deadline) == (None, "unknown_board")
    assert taskhistory.task_history(home, bridge, "dept-x", "t_nope", NOW, deadline) == (None, "unknown_card")
    # No bridge directory at all is a card with kanban history only.
    payload, reason = taskhistory.task_history(home, None, "dept-x", "t_run", NOW, deadline)
    assert reason == "ok" and payload["stats"]["jobs"] == 0
    assert not [entry for entry in payload["entries"] if entry["source"] == "bridge"]


def test_a_closed_job_opens_its_timeline_with_its_creation(tmp_path):
    # What happened at a moment is what happened then: a finished job's timeline starts
    # with its creation and closes with its end, not with its ending twice.
    home = tmp_path / "hermes"
    make_board(home / "kanban" / "boards", "dept-x",
               tasks=[("t_done", "Close the graph", "atlas", "done",
                       NOW - 900, NOW - 800, NOW - 60, NOW - 60, "lead")])
    bridge = tmp_path / "pi-bridge"
    write_job(bridge, "pb-9", {"job_id": "pb-9", "status": "completed",
                               "created_at": NOW - 600, "updated_at": NOW - 60,
                               "finished_at": NOW - 60,
                               "task": "work on [kanban:dept-x/t_done]",
                               "origin": {"profile": "atlas"},
                               "queue": {"queued_at": NOW - 600},
                               "wake": {"delivered": True, "at": NOW - 55},
                               "watchdog": {}}, NOW - 60)
    payload, reason = taskhistory.task_history(home, bridge / "jobs", "dept-x", "t_done",
                                               NOW, time.monotonic() + 5)
    assert reason == "ok"
    bridge_entries = [entry for entry in payload["entries"] if entry["source"] == "bridge"]
    assert [entry["text"] for entry in bridge_entries] == ["job created", "job completed",
                                                           "wake delivered"]
    assert [entry["at"] for entry in bridge_entries] == \
           sorted(entry["at"] for entry in bridge_entries)
    # A job that is over can be talked to no more, so nothing in its past is live.
    assert not [entry for entry in bridge_entries if entry["active"]]


def test_recent_cards_picks_the_newest_unique_ones():
    tasks = [{"id": f"b:t{i}", "updatedAt": iso(NOW - i * 10)} for i in range(12)]
    tasks += [{"id": "b:t0"}, {"id": "bad id"}, {"title": "no id"}, {"id": "b:t99", "updatedAt": None}]
    assert taskhistory.recent_cards(tasks, limit=3) == [("b", "t0"), ("b", "t1"), ("b", "t2")]
    assert taskhistory.recent_cards([], limit=3) == []
    assert taskhistory.recent_cards(None, limit=3) == []


def test_snapshot_history_previews_without_repeating_the_card(tmp_path):
    home, bridge = history_home(tmp_path)
    tasks = [{"id": "dept-x:t_run", "updatedAt": iso(NOW - 60)}]
    history = taskhistory.snapshot_history(home, bridge, tasks, NOW, time.monotonic() + 5)
    assert list(history) == ["dept-x:t_run"]
    card = history["dept-x:t_run"]
    assert set(card) == {"count", "newest_at", "active_count", "truncated", "entries"}
    assert card["count"] == len(card["entries"]) <= taskhistory.SNAPSHOT_ENTRIES_PER_CARD
    # The preview is a window: it says so when the card has more than the window shows.
    assert card["truncated"] is False
    assert card["active_count"] == sum(1 for entry in card["entries"] if entry["active"])
    assert card["newest_at"] == max(entry["at"] for entry in card["entries"])
    # The card list already states the card's own created/started/finished row; a preview
    # repeats nothing of it.
    assert not [entry for entry in card["entries"] if entry["ref"] == "task"]
    assert taskhistory.snapshot_history(home, bridge, [], NOW, time.monotonic() + 5) == {}


def test_snapshot_history_budget_shaves_the_oldest_window_then_drops_a_card(tmp_path, monkeypatch):
    home = tmp_path / "hermes"
    body = "x" * 300
    make_board(home / "kanban" / "boards", "dept-x",
               tasks=[(f"t{i}", f"Card {i}", "atlas", "running", NOW - 900, NOW - 800,
                       NOW - i * 100, None, "lead") for i in range(4)],
               comments=[(f"t{i}", "lead", f"note {i} {body}", NOW - i * 100) for i in range(4)
                         for _ in range(3)])
    tasks = [{"id": f"dept-x:t{i}", "updatedAt": iso(NOW - i * 100)} for i in range(4)]
    deadline = time.monotonic() + 5
    full = taskhistory.snapshot_history(home, None, tasks, NOW, deadline)
    assert set(full) == {f"dept-x:t{i}" for i in range(4)}

    # A budget that hurts but is not desperate takes entries, not cards, and takes them
    # from the oldest card first: every card keeps its place in the graph.
    monkeypatch.setattr(taskhistory, "SNAPSHOT_HISTORY_BYTES", 2048)
    shaved = taskhistory.snapshot_history(home, None, tasks, NOW, deadline)
    assert set(shaved) == set(full), "no card is erased while entries are left to take"
    windows = [len(shaved[card]["entries"]) for card in sorted(shaved)]
    assert windows == sorted(windows, reverse=True), "older cards hold no more than newer ones"
    assert all(shaved[card]["truncated"] is True for card in shaved if
               len(shaved[card]["entries"]) < len(full[card]["entries"]))
    assert all(shaved[card]["count"] == len(shaved[card]["entries"]) for card in shaved)

    # A desperate budget erases cards, and what it erases is the oldest of them.
    monkeypatch.setattr(taskhistory, "SNAPSHOT_HISTORY_BYTES", 700)
    tight = taskhistory.snapshot_history(home, None, tasks, NOW, deadline)
    assert tight, "the newest card is worth its bytes"
    missing = {card for card in full if card not in tight}
    assert missing, "the budget has to drop something"
    oldest_kept = min(tight[card]["newest_at"] for card in tight)
    assert all(full[card]["newest_at"] < oldest_kept for card in missing)


# ---------------------------------------------------------------- the snapshot

def test_snapshot_v3_over_http(tmp_path):
    instance, base = start_server(tmp_path)
    try:
        status, body = fetch(base + "/snapshot")
        assert status == 200
        data = json.loads(body)
        assert data["snapshot_version"] == 3

        for node in data["agents"]:
            assert {"parent", "depth", "state_since", "state_duration_s",
                    "last_progress_at", "last_progress_age_s"} <= set(node), node["id"]
            assert isinstance(node["depth"], int) and node["depth"] >= 0
            assert node["state_duration_s"] is None or node["state_duration_s"] >= 0
            assert node["last_progress_age_s"] is None or node["last_progress_age_s"] >= 0
            assert node["parent"] is None or any(other["id"] == node["parent"]
                                                 for other in data["agents"]), node["id"]
        assert {node["kind"] for node in data["agents"]} & {"profile", "pi_job"}
        job_node = next(node for node in data["agents"] if node["kind"] == "pi_job")
        assert job_node["profile"] == "atlas" and job_node["task"] == "dept-x:t_run"

        # Endpoints resolve against what the response actually draws.  A record -- a node,
        # a card, a job -- is named by its id, and a person is named by the id of the node
        # that draws them, so an endpoint is never a bare name a reader must classify.
        records = ({node["id"] for node in data["agents"]}
                   | {f"card:{task['id']}" for task in data["tasks"]}
                   | {f"pi_job:{job['job_id']}" for job in data["pi_jobs"] if job.get("job_id")}
                   | {"user"})
        for edge in data["edges"]:
            assert set(edge) == EDGE_FIELDS, edge
            assert edge["kind"] in team.EDGE_KINDS
            assert edge["type"] in V2_TYPES or (edge["kind"] == "wake" and edge["type"] is None)
            assert edge["from"] != edge["to"], edge
            for end in (edge["from"], edge["to"]):
                assert ENDPOINT_SHAPE.fullmatch(end or ""), edge
                assert end in records, (edge, sorted(records)[:8])

        cards = {task["id"] for task in data["tasks"]}
        history = data["history"]
        assert set(history) <= cards
        assert "dept-x:t_run" in history
        preview = history["dept-x:t_run"]
        assert preview["count"] == len(preview["entries"]) > 0
        assert all(set(entry) == ENTRY_FIELDS for entry in preview["entries"])

        # The full history of one card, and the errors that say which half is missing.
        status, body = fetch(base + "/task/history?board=dept-x&id=t_run")
        assert status == 200
        detail = json.loads(body)
        assert detail["task"] == "dept-x:t_run" and detail["count"] == len(detail["entries"])
        assert {entry["source"] for entry in detail["entries"]} == {"kanban", "bridge"}
        assert fetch(base + "/task/history?board=dept-zz&id=t_run")[0] == 404
        status, body = fetch(base + "/task/history?board=dept-x&id=t_nope")
        assert status == 404 and json.loads(body)["reason"] == "unknown_card"
        for query in ("", "?board=dept-x", "?id=t_run", "?board=dept-x&id=..",
                      "?board=dept-x&id=t_run&id=t_run", "?board=dept-x&id=t_run&evil=1"):
            assert fetch(base + "/task/history" + query)[0] == 400, query
        # Nothing else lives under /task/: a name the sidecar does not serve is refused
        # rather than answered by the card reader that /kanban/task uses.
        assert fetch(base + "/task/anything")[0] == 404
        assert fetch(base + "/task/history/")[0] == 404

        # Filters narrow the preview with the cards they belong to.
        for query in ("?board=dept-x", "?profile=atlas", "?board=dept-x&profile=atlas",
                      "?board=dept-y"):
            filtered = json.loads(fetch(base + "/snapshot" + query)[1])
            assert filtered["snapshot_version"] == 3
            assert set(filtered["history"]) <= {task["id"] for task in filtered["tasks"]}
        assert json.loads(fetch(base + "/snapshot?board=dept-y")[1])["history"] == {}
    finally:
        instance.server_close()


def synthetic_snapshot(events=300, cards=6, previews=3, preview_bytes=200):
    task_ids = [f"b:t{i}" for i in range(cards)]
    events = [{"from": "hermes:a", "to": "hermes:b", "at": iso(NOW - index),
               "text": "x" * 2000} for index in range(events)]
    history = {card: {"count": 1, "newest_at": iso(NOW - index * 10), "active_count": 1,
                      "entries": [dict({"at": iso(NOW - index * 10), "kind": "comment",
                                        "actor": "atlas", "target": None, "source": "kanban",
                                        "active": True, "ref": f"{card}#c1"},
                                       text="y" * preview_bytes)]}
               for index, card in enumerate(task_ids[:previews])}
    return {
        "snapshot_version": 3, "at": iso(NOW),
        "agents": [{"id": "profile:default", "kind": "profile", "profile": "default",
                    "parent": None, "depth": 0},
                   {"id": "hermes:a", "kind": "hermes", "profile": "atlas"},
                   {"id": "hermes:b", "kind": "hermes", "profile": "bob"}],
        "runs": [], "issues": [], "links": [],
        "events": events,
        "tasks": [{"id": card, "board": "b", "assignee": "atlas", "status": "running",
                   "updatedAt": iso(NOW - index * 10)} for index, card in enumerate(task_ids)],
        "boards": [], "usage": [], "gpus": [{"id": "gpu0", "history": []}],
        "services": [], "metrics": [], "piAgents": [], "piLinks": [],
        "pi_jobs": [], "edges": [], "stalls": [], "employees": ["default"],
        "history": history,
        "sources": [{"id": "hermes", "status": "available", "detail": "Engine state."},
                    {"id": "kanban", "status": "available", "detail": "Board state."},
                    {"id": "team", "status": "available", "detail": "Team state."}],
    }


def test_encode_snapshot_keeps_the_shape_when_it_fits():
    snapshot = synthetic_snapshot(events=2, previews=1)
    body = json.loads(server.encode_snapshot(snapshot))
    assert body["snapshot_version"] == 3
    assert len(body["events"]) == 2 and len(body["history"]) == 1
    assert all(entry["status"] == "available" for entry in body["sources"])


def test_overflow_pays_for_the_preview_before_the_sources_have_room():
    body = json.loads(server.encode_snapshot(synthetic_snapshot()))
    assert len(json.dumps(body, separators=(",", ":")).encode()) <= server.MAX_SNAPSHOT_BYTES
    assert body["snapshot_version"] == 3
    assert len(body["events"]) < 300, "the budget has to bite somewhere"
    kept = {task["id"] for task in body["tasks"]}
    assert kept, "the newest cards stay"

    # A preview is not whatever the trim happened to leave over: the response keeps the
    # preview of every card it still draws and pays for it with source records instead.
    assert set(body["history"]) == {card for card in synthetic_snapshot()["history"] if card in kept}
    # The previews keep the order the graph put them in, newest card first.
    order = [card for card, value in sorted(synthetic_snapshot()["history"].items(),
                                            key=lambda item: item[1]["newest_at"], reverse=True)]
    retained = list(body["history"])
    assert retained == [card for card in order if card in retained]
    assert all(entry["status"] == "partial" for entry in body["sources"]
               if entry["id"] in {"hermes", "kanban"})


def test_a_preview_the_response_cannot_carry_leaves_before_a_source_record_does():
    # What is untrimmable is untrimmable: when the smallest source share still cannot carry
    # the previews, the previews leave and the records a v2 reader already had stay.
    snapshot = synthetic_snapshot(events=0, cards=1, previews=1, preview_bytes=900)
    envelope = server.json_body({**snapshot, "history": {},
                                 "metrics": [{"id": "m0", "value": ""}]})
    snapshot["metrics"] = [{"id": "m0", "value": "x" * (server.MAX_SNAPSHOT_BYTES - len(envelope) - 400)}]
    body = json.loads(server.encode_snapshot(snapshot))
    assert body["snapshot_version"] == 3
    assert body["metrics"], "the telemetry that cannot be trimmed stays"
    assert body["history"] == {}, "the preview is what the response gives up first"
    assert len(json.dumps(body, separators=(",", ":")).encode()) <= server.MAX_SNAPSHOT_BYTES


def test_the_mirror_nodes_cost_the_team_source_their_own_bytes():
    # The job and subagent nodes the graph mirrors out of pi_jobs[] are team records. When
    # they are what runs out of room, the profile store must not be reported as the source
    # that failed, and the newest of the mirror is what stays.
    snapshot = synthetic_snapshot(events=0, cards=2, previews=0)
    snapshot["agents"] = [node for node in snapshot["agents"] if node.get("kind") == "profile"]
    snapshot["agents"] += [{"id": f"pi_job:pb-{index}", "kind": "pi_job", "jobId": f"pb-{index}",
                            "profile": "atlas", "parent": "profile:default", "depth": 2,
                            "detail": "z" * 1000}
                           for index in range(600)]
    # A node is drawn where its job row is drawn, so the rows have to exist for the nodes to
    # be the thing the budget negotiates over.
    snapshot["pi_jobs"] = [{"job_id": f"pb-{index}", "profile": "atlas", "profile_source": "bridge",
                            "status": "completed", "open": False, "task": None, "board": None,
                            "started_at": iso(NOW - index * 20), "updated_at": iso(NOW - index * 20)}
                           for index in range(600)]
    body = json.loads(server.encode_snapshot(snapshot))
    status = {entry["id"]: entry["status"] for entry in body["sources"]}
    assert status["hermes"] == "available", "the profile store is not what had to go"
    assert status["team"] == "partial"
    kept = [node["id"] for node in body["agents"] if node["kind"] == "pi_job"]
    assert kept and len(kept) < 600
    assert kept[0] == "pi_job:pb-0", "the newest job is the one worth drawing"
    assert {node["jobId"] for node in body["agents"] if node["kind"] == "pi_job"} \
        == {job["job_id"] for job in body["pi_jobs"]}, "nodes and rows name the same jobs"
    assert len(json.dumps(body, separators=(",", ":")).encode()) <= server.MAX_SNAPSHOT_BYTES


def test_a_mirror_is_billed_to_the_team_that_mirrored_it_not_to_the_source_it_came_from():
    # A subagent node is copied out of a run record the Pi collector reported and keeps that
    # record's id.  Billing the node by the source of the record it was copied from filed the
    # workers under the pi window, at its tail, where the budget drops records first -- a live
    # snapshot then drew every job that had spawned a subagent and none of the subagents
    # themselves.  A mirror is billed for what it is, not for where its twin came from.
    snapshot = synthetic_snapshot(events=0, cards=2, previews=0)
    snapshot["sources"].append({"id": "pi", "kind": "service", "label": "Pi Bridge",
                                "status": "available", "detail": "Bridge records read."})
    mirrors, jobs = [], []
    for index in range(40):
        mirrors.append({"id": f"pi_job:pb-{index}", "kind": "pi_job", "jobId": f"pb-{index}",
                        "profile": "atlas", "parent": "profile:default", "depth": 1,
                        "status": "completed", "updatedAt": iso(NOW - index * 20),
                        "detail": "z" * 12000})
        mirrors.append({"id": f"subagent:s{index}", "kind": "subagent", "profile": "atlas",
                        "parent": f"pi_job:pb-{index}", "depth": 2, "status": "completed",
                        "updatedAt": iso(NOW - index * 20 - 10), "task": "w" * 12000})
        jobs.append({"job_id": f"pb-{index}", "profile": "atlas", "profile_source": "bridge",
                     "status": "completed", "open": False, "task": None, "board": None,
                     "started_at": iso(NOW - index * 20), "updated_at": iso(NOW - index * 20)})
    snapshot["agents"] = snapshot["agents"][:1] + mirrors
    snapshot["pi_jobs"] = jobs
    # The same records as runs, stamped by the collector that read them.
    snapshot["runs"] = [{"id": node["id"], "kind": node["kind"], "source": "pi",
                         "updatedAt": node["updatedAt"]} for node in mirrors
                        if node["kind"] == "subagent"]
    body = json.loads(server.encode_snapshot(snapshot))

    status = {entry["id"]: entry["status"] for entry in body["sources"]}
    assert status["pi"] == "available", "the pi window lost nothing here"
    assert status["team"] == "partial", "the mirror layer is what had to go"
    drawn = [node["kind"] for node in body["agents"] if node.get("kind") in team.MIRROR_NODE_KINDS]
    assert drawn.count("subagent") >= 1 and drawn.count("pi_job") >= 1, drawn


def test_a_trimmed_body_draws_only_the_trees_it_can_back_up():
    # Two lists trimmed by the same share of bytes keep the same number of records and not the
    # same records: the job rows and the job nodes age on different clocks, so their prefixes
    # part ways.  A body with 18 job nodes beside 18 job rows naming different jobs is worse
    # than one with fewer of both, so job nodes are drawn from the jobs that survived, and a
    # subagent only appears where the job that ran it appears too.
    snapshot = synthetic_snapshot(events=0, cards=2, previews=0)
    mirrors, jobs = [], []
    for index in range(40):
        mirrors.append({"id": f"pi_job:pb-{index}", "kind": "pi_job", "jobId": f"pb-{index}",
                        "profile": "atlas", "parent": "profile:default", "depth": 1,
                        "status": "completed",
                        "updatedAt": iso(NOW - index * 20 - (12 if index % 2 else 0)),
                        "detail": "z" * 12000})
        mirrors.append({"id": f"subagent:s{index}", "kind": "subagent", "profile": "atlas",
                        "parent": f"pi_job:pb-{index}", "depth": 2, "status": "completed",
                        "updatedAt": iso(NOW - index * 20 - 10), "task": "w" * 12000})
        jobs.append({"job_id": f"pb-{index}", "profile": "atlas", "profile_source": "bridge",
                     "status": "completed", "open": False, "task": None, "board": None,
                     "started_at": iso(NOW - index * 20), "updated_at": iso(NOW - index * 20)})
    snapshot["agents"] = snapshot["agents"][:1] + mirrors
    snapshot["pi_jobs"] = jobs
    body = json.loads(server.encode_snapshot(snapshot))

    assert len(body["agents"]) < len(snapshot["agents"]), "the budget has to bite"
    assert {entry["id"]: entry["status"] for entry in body["sources"]}["team"] == "partial"
    rows = {job["job_id"] for job in body["pi_jobs"]}
    nodes = {node["jobId"] for node in body["agents"] if node.get("kind") == "pi_job"}
    assert nodes == rows, "a job node and a job row name the same jobs"
    assert 0 < len(rows) < 40, rows
    drawn = {node["id"] for node in body["agents"]}
    kinds = [node["kind"] for node in body["agents"]]
    assert "subagent" in kinds, "no whole layer goes first"
    assert all(node.get("parent") in drawn for node in body["agents"] if node.get("parent"))
    by_id = {node["id"]: node for node in body["agents"]}
    for node in body["agents"]:
        depth, current = 0, node
        while current.get("parent"):
            depth, current = depth + 1, by_id[current["parent"]]
        assert node["depth"] == depth, node["id"]
    assert len(json.dumps(body, separators=(",", ":")).encode()) <= server.MAX_SNAPSHOT_BYTES


def test_settle_parents_repairs_only_what_it_has_to():
    lead = {"id": "profile:default", "kind": "profile", "parent": None, "depth": 0}
    job = {"id": "pi_job:pb-1", "kind": "pi_job", "parent": "profile:default", "depth": 1}
    child = {"id": "subagent:s1", "kind": "subagent", "parent": "pi_job:pb-1", "depth": 2}

    whole = team.settle_parents([lead, job, child])
    assert all(node is original for node, original in zip(whole, [lead, job, child])), \
        "a tree that already resolves comes back untouched"

    dropped = team.settle_parents([lead, child])
    assert dropped == [lead, {**child, "parent": None, "depth": 0}]
    assert child["parent"] == "pi_job:pb-1", "the caller's records are not rewritten"

    # A parent chain that closes on itself is a fact the sources never state; the tree is
    # still drawn rather than hung, because a snapshot must not stall on one bad record.
    loop = [{"id": "pi_job:a", "kind": "pi_job", "parent": "pi_job:b", "depth": 1},
            {"id": "pi_job:b", "kind": "pi_job", "parent": "pi_job:a", "depth": 1}]
    assert [(node["id"], node["parent"], node["depth"]) for node in team.settle_parents(loop)] == \
        [("pi_job:a", "pi_job:b", 1), ("pi_job:b", "pi_job:a", 0)]


def test_an_envelope_that_cannot_be_trimmed_enough_is_refused(monkeypatch):
    monkeypatch.setattr(server, "MAX_SNAPSHOT_BYTES", 4096)
    snapshot = synthetic_snapshot(events=0, previews=0)
    snapshot["metrics"] = [{"id": f"m{i}", "value": "x" * 100} for i in range(200)]
    try:
        server.encode_snapshot(snapshot)
    except server.SnapshotTooLarge:
        pass
    else:
        raise AssertionError("an untrimmable envelope must be refused, not truncated")


def test_a_trimmed_pi_window_still_names_the_live_execution():
    # The pi partition is usually two or three records, so a share of it keeps none, and a
    # graph that draws finished jobs while hiding the run that is happening now hides the
    # one fact nothing else in the body reports. One record is kept, and the source says it
    # was trimmed.
    snapshot = synthetic_snapshot(events=0, cards=2, previews=0)
    snapshot["sources"].append({"id": "pi", "kind": "service", "label": "Pi Bridge",
                                "status": "available", "detail": "Bridge records read."})
    live = {"id": "pi:live", "kind": "pi", "name": "Pi Bridge", "source": "pi", "profile": None,
            "status": "running", "task": "the run in progress",
            "updatedAt": iso(NOW - 1000), "startedAt": iso(NOW - 2000)}
    mirrors, jobs = [], []
    for index in range(40):
        mirrors.append({"id": f"pi_job:pb-{index}", "kind": "pi_job", "jobId": f"pb-{index}",
                        "profile": "atlas", "parent": "profile:default", "depth": 1,
                        "status": "completed", "updatedAt": iso(NOW - index * 20),
                        "detail": "z" * 14000})
        jobs.append({"job_id": f"pb-{index}", "profile": "atlas", "profile_source": "bridge",
                     "status": "completed", "open": False, "task": None, "board": None,
                     "started_at": iso(NOW - index * 20), "updated_at": iso(NOW - index * 20)})
    snapshot["agents"] = snapshot["agents"][:1] + [live] + mirrors
    snapshot["pi_jobs"] = jobs
    body = json.loads(server.encode_snapshot(snapshot))

    status = {entry["id"]: entry["status"] for entry in body["sources"]}
    assert len(body["agents"]) < len(snapshot["agents"]), "the budget did bite"
    assert status["pi"] == "partial", "the window was still cut"
    drawn = [node for node in body["agents"] if node.get("kind") == "pi"]
    assert [node["id"] for node in drawn] == ["pi:live"], "the live execution stays drawn"
    assert len(json.dumps(body, separators=(",", ":")).encode()) <= server.MAX_SNAPSHOT_BYTES
