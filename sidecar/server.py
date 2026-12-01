#!/usr/bin/env python3
"""Local Hermes WebUI sidecar. Run with python3 -B sidecar/server.py."""

import hmac
import json
import os
import sqlite3
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from http import HTTPStatus
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from activity import ActivityTracker, collect_activity
from comms import collect_comms, team_communications, correlate_pi_events
from history import BackgroundCollector, HistoryStore, RANGES
from kanban import BOARD_SLUG, collect_kanban, read_kanban_task, read_kanban_board
from pi_direct import bridge_ownership, collect_pi_direct
from pi_integration import collect_pi_bridge
from pi_roles import read_pi_roles
from pi_web_activity import PiWebActivity
import taskhistory
import team
from topology import classify, pi_topology
from telemetry import (
    DB_TIME_LIMIT, MetricsOrigin, bounded_read, collect_gpu, collect_hermes, collect_metrics,
    collect_pi, collect_systemd, parse_metrics_origin, source, utc,
)

HOST = "127.0.0.1"
PORT = 17882
SNAPSHOT_TTL = 5.0
BACKGROUND_INTERVAL = 30.0
HISTORY_SAMPLES = 120
MAX_THREADS = 12
MAX_OUTPUT_AGENTS = 480
# The graph animates a rolling window, not an archive: an event older than a screenful
# is read from the card it belongs to, which is what /task/history is for.
MAX_OUTPUT_EVENTS = 140
MAX_OUTPUT_USAGE = 400
# What /snapshot says about its own shape; 3 added hierarchy, directed edges and the
# per-card history preview on top of the v2 envelope.
SNAPSHOT_VERSION = 3
# A card preview reads every board it previews and scans the bridge job directories,
# which is more work than one board query, so it gets its own budget.
HISTORY_TIME_LIMIT = 3.0
# WebUI limits proxied response bodies to 512 KiB.
MAX_SNAPSHOT_BYTES = 500 * 1024
AUTH_HEADER = "X-Hermes-Sidecar-Token"
DEFAULT_WORKER_STALL_S = 900
DEFAULT_CARD_STALL_S = 1800
DEFAULT_PI_JOBS_LIMIT = 48
DEFAULT_ACTIVITY_STALL_S = 600
DEFAULT_ACTIVITY_FRESH_S = 45


def bounded_env_int(name, default, minimum, maximum):
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return min(max(value, minimum), maximum)


@dataclass(frozen=True)
class Config:
    token_file: Path
    hermes_home: Path
    webui_state: Path
    vllm_origin: MetricsOrigin | None
    systemd_scope: str
    gpu_ssh_user: str | None = None
    history_dir: Path | None = None
    pi_bridge_home: Path | None = None
    pi_sessions: Path | None = None
    pi_web_socket: Path | None = None
    stall_worker_s: int = DEFAULT_WORKER_STALL_S
    stall_card_s: int = DEFAULT_CARD_STALL_S
    pi_jobs_limit: int = DEFAULT_PI_JOBS_LIMIT
    activity_stall_s: int = DEFAULT_ACTIVITY_STALL_S
    activity_fresh_s: int = DEFAULT_ACTIVITY_FRESH_S

    @property
    def bridge_jobs_dir(self) -> Path | None:
        """Native Pi Bridge job records, the wake evidence behind the comms tape."""
        return None if self.pi_bridge_home is None else self.pi_bridge_home / "jobs"

    @classmethod
    def from_environment(cls):
        home = Path.home() / ".hermes"
        hermes_home = Path(os.getenv("HCC_HERMES_HOME") or home).expanduser()
        webui_state = Path(os.getenv("HERMES_WEBUI_STATE_DIR") or home / "webui").expanduser()
        token = Path(os.getenv("HERMES_EXT_SIDECAR_TOKEN_FILE")
                     or webui_state / "sidecar-auth" / "hermes-command-center.token").expanduser()
        origin = os.getenv("HCC_VLLM_ORIGIN")
        if origin is None:
            origin = "http://127.0.0.1:" + os.getenv("HCC_VLLM_PORT", "8000")
        scope = os.getenv("HCC_SYSTEMD_SCOPE", "both")
        return cls(token, hermes_home, webui_state, parse_metrics_origin(origin),
                   scope if scope in {"user", "system", "both"} else "both", os.getenv("HCC_GPU_SSH_USER"),
                   webui_state / ".hermes-command-center" / "telemetry",
                   Path(os.getenv("PI_BRIDGE_HOME") or Path.home() / ".local/state/pi-bridge").expanduser(),
                   Path(os.getenv("PI_CODING_AGENT_DIR") or Path.home() / ".pi/agent").expanduser() / "sessions",
                   Path.home() / ".pi-web/sessiond.sock",
                   bounded_env_int("HCC_WORKER_STALL_S", DEFAULT_WORKER_STALL_S, 30, 86_400),
                   bounded_env_int("HCC_CARD_STALL_S", DEFAULT_CARD_STALL_S, 30, 86_400),
                   bounded_env_int("HCC_PI_JOBS_LIMIT", DEFAULT_PI_JOBS_LIMIT, 1, 48),
                   bounded_env_int("HCC_ACTIVITY_STALL_S", DEFAULT_ACTIVITY_STALL_S, 60, 86_400),
                   bounded_env_int("HCC_ACTIVITY_FRESH_S", DEFAULT_ACTIVITY_FRESH_S, 5, 600))


def collected(function, fallback):
    try:
        return function()
    except (OSError, ValueError, HTTPException, sqlite3.Error, subprocess.SubprocessError):
        return fallback


def json_body(snapshot):
    return json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class SnapshotTooLarge(ValueError):
    """Even the fixed telemetry envelope exceeds the proxy budget."""


def _job_id(job):
    """The job id a pi_jobs[] entry reports, or None."""
    ident = job.get("job_id")
    return ident if isinstance(ident, str) and ident else None


def _mirrored_job(node):
    """Which pi_jobs[] entry a job node stands for: its jobId, or its id's suffix.

    A node is keyed by jobId because its id carries the kind in front; the fallback lets a
    hand-made snapshot without the jobId field keep its nodes, since its id is still the
    job's with ``pi_job:`` in front of it.
    """
    ident = node.get("jobId")
    if isinstance(ident, str) and ident:
        return ident
    node_id = node.get("id")
    if isinstance(node_id, str) and node_id.startswith("pi_job:"):
        return node_id[len("pi_job:"):]
    return None


def _job_of_parent(node):
    """The job id a node's parent points at, or None when the parent is not a job."""
    parent = node.get("parent")
    if isinstance(parent, str) and parent.startswith("pi_job:"):
        return parent[len("pi_job:"):]
    return None


def encode_snapshot(snapshot):
    """The snapshot as bytes, inside the proxy budget.

    A response that has to be trimmed keeps its shape: whole records leave, newest first
    within each source, and the live gauges, services and source states never do.
    """
    body = json_body(snapshot)
    if len(body) <= MAX_SNAPSHOT_BYTES:
        return body

    # The card-history preview is part of what the reader is owed, not a leftover: the
    # search below pays for its bytes first and trims the sources around it. Every preview
    # entry can also be re-read from /task/history for its own card, so when there is
    # genuinely no room the preview is the first thing to go -- an event or a usage row
    # that a source reports exists nowhere else in the response.
    history = dict(snapshot.get("history") or {})

    pi_ids = {node["id"] for node in (*snapshot["agents"], *snapshot.get("runs", ()))
              if node.get("source") == "pi" or node.get("kind") == "pi"}
    pi_events = [event for event in snapshot["events"] if event["from"] in pi_ids or event["to"] in pi_ids]
    hermes_events = [event for event in snapshot["events"] if event["from"] not in pi_ids and event["to"] not in pi_ids]
    pi_nodes = [node for node in snapshot["agents"]
                if node["id"] in pi_ids and node.get("kind") not in team.MIRROR_NODE_KINDS]
    profiles = [node for node in snapshot["agents"] if node.get("kind") == "profile"]
    # The job and subagent nodes the team layer mirrors into the graph are team records,
    # not profile-store records: their loss says something about the bridge, and it must
    # not be written up as a Hermes profile that could not be read.  A mirror is billed by
    # what it is, not by the source that reported the record it was copied from -- the
    # subagent of a Pi job carries that record's pi stamp and its id, so billing by the
    # stamp filed the worker under the pi window, at its tail, where the budget dropped
    # every one of them while the jobs that spawned them stayed.
    mirror_nodes = sorted((node for node in snapshot["agents"]
                           if node.get("kind") in team.MIRROR_NODE_KINDS),
                          key=lambda node: str(node.get("updatedAt") or ""), reverse=True)
    hermes_nodes = [node for node in snapshot["agents"]
                    if node["id"] not in pi_ids and node.get("kind") != "profile"
                    and node.get("kind") not in team.MIRROR_NODE_KINDS]

    def limited_body(share):
        affected = set()

        def retain(records, source_id, *, newest_last=False):
            count = len(records) * share // 1024
            if count < len(records):
                affected.add(source_id)
            return records[len(records) - count:] if newest_last else records[:count]

        def pi_kept(kept):
            """Never let the Pi window empty out completely.

            A live Pi execution is the graph's marker that a run is happening at all, and the
            pi partition is usually a handful of records: a share of a list that short keeps
            none of them, which would hide the one fact a reader cannot recover from the rest
            of the body.  One record is kept, as a live gauge is kept, and the source still
            says it was trimmed.
            """
            if kept or not pi_nodes:
                return kept
            return [max(pi_nodes, key=lambda node: str(node.get("updatedAt") or ""))]

        # Give each source a share of the byte budget. Keep live gauges,
        # services and source states in every response.
        #
        # A mirror node stands for a record the body also carries, so its job nodes are
        # drawn from the jobs that survived rather than from a share of the node list: two
        # lists trimmed by the same share of bytes keep the same *number* of records and
        # not the same *records*, and a response holding 18 job nodes beside 18 job rows
        # naming different jobs is worse than one holding fewer of both.  A subagent is
        # drawn only where the job that ran it is drawn too, so the budget never shows the
        # leaf of a tree whose branch it dropped.
        jobs_kept = retain(snapshot.get("pi_jobs", []), "team")
        drawn_jobs = {job.get("job_id") for job in jobs_kept if job.get("job_id")}
        job_nodes = {_mirrored_job(node): node for node in mirror_nodes
                     if node.get("kind") == "pi_job" and _mirrored_job(node)}
        mirrors = [job_nodes[_job_id(job)] for job in jobs_kept
                   if _job_id(job) and _job_id(job) in job_nodes]
        mirrors += [node for node in mirror_nodes
                    if node.get("kind") == "subagent" and _job_of_parent(node) in drawn_jobs]
        if len(mirrors) < len(mirror_nodes):
            affected.add("team")
        agents = (profiles + pi_kept(retain(pi_nodes, "pi")) + retain(hermes_nodes, "hermes") + mirrors)
        # A node whose parent left with the trimmed records is shown as the root of the
        # fragment the reader holds, with its depth recounted, so "parent names a node of
        # agents[]" still holds in a trimmed response.
        agents = team.settle_parents(agents)
        ids = {node["id"] for node in agents}
        topology_ids = ids | {node["id"] for node in snapshot.get("piAgents", ())}
        events = sorted(retain(pi_events, "pi") + retain(hermes_events, "hermes"),
                        key=lambda event: event["at"] or "", reverse=True)
        # An edge connects two records the reader has: its endpoints resolve against the
        # retained cards, not the full ones, so a trimmed card never leaves a dangling
        # line behind, which is the rule the "links" filter below already follows for
        # trimmed nodes.
        tasks_kept = retain(snapshot["tasks"], "kanban")
        edges_kept = team.live_edges(retain(snapshot.get("edges", []), "team"), ids,
                                     {task["id"] for task in tasks_kept if task.get("id")})
        if len(edges_kept) != len(snapshot.get("edges", ())):
            affected.add("team")
        clipped = {
            **snapshot,
            "agents": agents,
            "runs": retain(snapshot.get("runs", []), "hermes"),
            "issues": retain(snapshot.get("issues", []), "hermes"),
            "events": events,
            "links": [edge for edge in snapshot["links"] if edge["from"] in ids and edge["to"] in ids],
            "piLinks": [edge for edge in snapshot.get("piLinks", ())
                        if edge["from"] in topology_ids and edge["to"] in topology_ids],
            "tasks": tasks_kept,
            "usage": retain(snapshot["usage"], "hermes"),
            # Team records are newest first; trimming them is attributed to the team source.
            "pi_jobs": jobs_kept,
            "edges": edges_kept,
            "gpus": [{**gpu, "history": retain(gpu.get("history", []), "gpu", newest_last=True)} for gpu in snapshot["gpus"]],
        }
        clipped["sources"] = [
            {**entry, "status": "partial", "detail": entry["detail"] + " Older records were limited by the proxy size budget."}
            if entry["id"] in affected and entry["status"] != "unavailable" else entry
            for entry in snapshot["sources"]
        ]
        return clipped

    # Retained records grow with the share. Keep the largest fitting candidate, with a
    # metadata-only envelope as the final fallback.
    def fits(candidate):
        return len(json_body(candidate)) <= MAX_SNAPSHOT_BYTES

    def search(previews):
        """The largest share that keeps the response inside the budget with these previews."""
        def body_at(share):
            return {**limited_body(share), "history": previews}

        best = body_at(0)
        if not fits(best):
            return None
        low, high = 1, 1023
        while low <= high:
            share = (low + high) // 2
            attempt = body_at(share)
            if fits(attempt):
                best, low = attempt, share + 1
            else:
                high = share - 1
        return best

    # The previews are paid for before the sources take their share, not out of whatever
    # the sources left over: the search above fills the budget to the byte, so a preview
    # that waited for leftovers would never be sent at all, and the layer that added them
    # would exist only in responses that never needed trimming.  The trim therefore keeps
    # as much of every source as still leaves room for the history key, and the previews
    # leave only when even the smallest source share cannot carry them -- the records a
    # v2 reader already had are worth more than the new ones when there is no room for both.
    best = search(history)
    if best is None:
        best = search({})
    if best is None:
        raise SnapshotTooLarge
    # A preview of a card the trim dropped from tasks has no node to attach it to, so it
    # goes with the card; nothing else about a preview is a source's loss.
    kept = {task.get("id") for task in best["tasks"]}
    best["history"] = {card: value for card, value in best["history"].items() if card in kept}
    return json_body(best)


class Snapshot:
    def __init__(self, config):
        self.config = config
        self.pool = ThreadPoolExecutor(6, thread_name_prefix="hcc-collector")
        self.refresh_lock = threading.Lock()
        self.expires = 0.0
        self.body = b""
        self.gpu_history = {}
        self.counters = {}
        self.source_success = {}
        self.activity_tracker = ActivityTracker()
        self.history = None
        self.history_error = False
        self.pi_web = PiWebActivity(config.pi_web_socket) if config.pi_web_socket is not None else None
        if config.history_dir is not None:
            try:
                self.history = HistoryStore(config.history_dir)
            except (OSError, ValueError, sqlite3.Error):
                self.history_error = True

    def close(self):
        if self.pi_web is not None:
            self.pi_web.close()
        self.pool.shutdown(wait=True)

    def load(self):
        # A single refresh populates the cache for simultaneous requests.
        with self.refresh_lock:
            if time.monotonic() >= self.expires:
                snapshot = self.refresh()
                if self.history is not None:
                    try:
                        self.history.record(time.time(), snapshot["usage"], snapshot["gpus"], snapshot["metrics"])
                        self.history_error = False
                    except (OSError, ValueError, sqlite3.Error):
                        self.history_error = True
                if self.config.history_dir is not None:
                    status = "unavailable" if self.history_error or self.history is None else "available"
                    snapshot["sources"].append({
                        **source("history", "HCC telemetry history", status,
                                 "Persistent collection is active." if status == "available" else "The private telemetry store could not be written."),
                        "lastSuccessAt": snapshot["at"] if status == "available" else self.source_success.get("history"),
                        "missing": [] if status == "available" else ["New observed deltas and historical engine/GPU samples"],
                        "limits": ["31 days", "64 MiB"],
                        "recommendation": None if status == "available" else "Inspect the HCC telemetry directory and the sidecar write exception.",
                    })
                    if status == "available":
                        self.source_success["history"] = snapshot["at"]
                snapshot["usage"] = [
                    {key: value for key, value in row.items() if key not in {"counterKey", "counterCreatedAt"}}
                    for row in snapshot["usage"] if any(row.get(key) for key in ("input", "output", "cached", "reasoning", "requests"))
                ]
                self.body = encode_snapshot(snapshot)
                self.expires = time.monotonic() + SNAPSHOT_TTL
            return self.body

    def filtered(self, board, profile):
        body = self.load()
        if board is None and profile is None:
            return body
        return json_body(team.apply_filters(json.loads(body), board, profile))

    def with_gpu_history(self, gpus, at):
        if not gpus:
            return
        # Keep history only for devices still enumerated by the driver.
        current = {}
        for gpu in gpus:
            history = self.gpu_history.get(gpu["id"], deque(maxlen=HISTORY_SAMPLES))
            history.append({"at": at, **{key: gpu[key] for key in ("utilization", "memoryUsed", "temperature", "power")}})
            current[gpu["id"]] = history
            gpu["history"] = list(history)
        self.gpu_history = current

    def metric_counter_delta(self, kind, current, now):
        previous_sample = self.counters.pop(kind, None)
        if not current:
            return None
        self.counters[kind] = (current, now)
        if previous_sample is None:
            return None
        previous, at = previous_sample
        elapsed = now - at
        if (0 < elapsed <= BACKGROUND_INTERVAL * 2 and previous.keys() == current.keys()
                and all(current[key] >= previous[key] for key in current)):
            return sum(current[key] - previous[key] for key in current), elapsed
        return None

    def observed_metrics(self, metrics):
        data = {key: None for key in ("running", "waiting", "kvCache", "throughput", "ttftMs")}
        if metrics is None:
            self.counters.clear()
            return data, {**source("vllm", "vLLM", "unavailable", "The configured Prometheus endpoint could not be read."),
                          "missing": list(data),
                          "recommendation": "Verify the configured vLLM origin and that its read-only /metrics endpoint is reachable."}
        now = time.monotonic()
        generation = self.metric_counter_delta("generation", metrics.get("generation"), now)
        if generation:
            data["throughput"] = round(generation[0] / generation[1], 2)
        ttft_sum = metrics.get("ttftSum", {})
        ttft_count = metrics.get("ttftCount", {})
        paired = ttft_sum.keys() == ttft_count.keys()
        duration = self.metric_counter_delta("ttftSum", ttft_sum if paired else None, now)
        requests = self.metric_counter_delta("ttftCount", ttft_count if paired else None, now)
        if duration and requests and requests[0] > 0 and duration[1] == requests[1]:
            data["ttftMs"] = round(1000 * duration[0] / requests[0], 2)
        for key in ("running", "waiting", "kvCache"):
            data[key] = metrics.get(key)
        if data["kvCache"] is not None:
            data["kvCache"] *= 100
        present = sum(value is not None for value in data.values())
        recognized = present or self.counters
        state = "available" if present == len(data) else "partial" if recognized else "unavailable"
        detail = ("Throughput and first-token latency summarize activity between consecutive metric scrapes."
                  if recognized else "No recognized metrics were reported.")
        info = source("vllm", "vLLM", state, detail)
        info.update(missing=[key for key, value in data.items() if value is None],
                    limits=["Counter resets or a missing interval leave throughput unavailable.",
                            "For TTFT an interval needs at least one newly observed histogram sample.",
                            "Prometheus exposes engine aggregates without request or session identifiers."],
                    impact="Throughput and TTFT describe an engine interval. Per-active-request attribution is unavailable.")
        return data, info

    def refresh(self):
        config = self.config
        hermes = self.pool.submit(
            collected, partial(collect_hermes, config.hermes_home),
            ([], [], [], [], source("hermes", "Hermes profile state", "unavailable", "Profile state could not be read.")),
        )
        kanban = self.pool.submit(
            collected, partial(collect_kanban, config.hermes_home, time.monotonic() + DB_TIME_LIMIT),
            ([], [], source("kanban", "Hermes Kanban", "unavailable", "Kanban state could not be read.")),
        )
        comms = self.pool.submit(
            collected, partial(collect_comms, config.hermes_home, config.bridge_jobs_dir,
                               time.time(), time.monotonic() + DB_TIME_LIMIT),
            ([], source("comms", "Employee communications", "unavailable",
                        "Card comments and bridge wake signals could not be read.")),
        )
        gpu_label = "NVIDIA GPUs on vLLM host" if config.gpu_ssh_user else "NVIDIA GPUs"
        gpu = self.pool.submit(
            collected, partial(collect_gpu, config.vllm_origin, config.gpu_ssh_user),
            ([], source("gpu", gpu_label, "unavailable", "GPU telemetry could not be read.")),
        )
        systemd = self.pool.submit(
            collected, partial(collect_systemd, config.systemd_scope, config.hermes_home),
            ([], source("systemd", "Local services", "unavailable", "Systemd status could not be read.")),
        )
        pi_unavailable = source("pi", "Pi Bridge and Open Agents", "unavailable", "Pi source files could not be read.")
        pi = None if config.pi_bridge_home is not None and config.pi_sessions is not None else self.pool.submit(
            collected, partial(collect_pi, config.webui_state), ([], [], [], pi_unavailable))
        vllm = self.pool.submit(collected, partial(collect_metrics, config.vllm_origin), None) if config.vllm_origin else None
        agents, links, events, usage, hermes_source = hermes.result()
        if pi is None:
            native_pi = self.pool.submit(
                collected, partial(collect_pi_bridge, config.webui_state, config.pi_bridge_home, config.pi_sessions, agents),
                ([], [], [], [], pi_unavailable),
            )
            roles = self.pool.submit(collected, partial(read_pi_roles, config.pi_sessions.parent),
                                     ([], source("pi-roles", "Pi Open Agents roles", "unavailable", "Role inventory unavailable.")))
        tasks, boards, kanban_source = kanban.result()
        comms_events, comms_source = comms.result()
        gpus, gpu_source = gpu.result()
        services, systemd_source = systemd.result()
        metrics, vllm_source = self.observed_metrics(vllm.result() if vllm else None)
        pi_links, pi_roles, pi_diagnostics, pi_web_source = [], [], [], {}
        if pi is None:
            pi_agents, pi_links, pi_events, pi_services, pi_source = native_pi.result()
            pi_roles, roles_source = roles.result()
            pi_diagnostics.append(roles_source)
            live_sessions = None
            if self.pi_web is not None:
                live_sessions, pi_web_source = self.pi_web.snapshot()
                pi_diagnostics.append(pi_web_source)
                if not pi_web_source.get("runtimeAvailable"):
                    live_sessions = None
            bridge_sessions, active_bridge, ended_bridge = bridge_ownership(pi_agents)
            direct_nodes, direct_links, direct_events, direct_source = collect_pi_direct(
                config.pi_sessions, bridge_sessions, live_sessions, active_bridge, ended_bridge)
            pi_agents.extend(direct_nodes)
            pi_links.extend(direct_links)
            pi_events.extend(direct_events)
            pi_diagnostics.append(direct_source)
        else:
            pi_agents, pi_events, pi_services, pi_source = pi.result()
        links.extend(pi_links)
        epoch = time.time()
        now = utc(epoch)
        self.with_gpu_history(gpus, now)
        # Keep most recent Hermes records bounded across all profiles. Pi nodes
        # are already bounded and form their own independent source.
        agents.sort(key=lambda entry: entry["updatedAt"] or "", reverse=True)
        events.sort(key=lambda entry: entry["at"] or "", reverse=True)
        usage.sort(key=lambda entry: entry["at"] or "", reverse=True)
        if len(agents) > MAX_OUTPUT_AGENTS or len(events) > MAX_OUTPUT_EVENTS or len(usage) > MAX_OUTPUT_USAGE:
            hermes_source["status"] = "partial"
            hermes_source["detail"] = "Recent records shown. Some profile data is unavailable or exceeds collection limits."
        events = pi_events + events
        communications = sorted([item for item in events if item.get("channel") == "communication"], key=lambda item: item["at"] or "", reverse=True)
        technical = sorted([item for item in events if item.get("channel") != "communication"], key=lambda item: item["at"] or "", reverse=True)
        gateways = {service["gatewayProfile"] for service in services
                    if service.get("gatewayProfile") and service["status"] == "active"}
        hermes_nodes = agents
        agents, runs, issues, links = classify(pi_agents + hermes_nodes, links, communications + technical, tasks, epoch, gateways)
        pi_inventory, topology_links, recent_pi, recent_delegation = pi_topology(
            pi_agents, pi_links, hermes_nodes, agents, services, pi_roles, pi_web_source)
        # Usage retains its session ID for accounting when its graph node is
        # outside the visible agent/event window.
        team_data = collected(partial(team.collect_team, config, tasks, agents, runs, usage,
                                      communications + technical, epoch), None)
        if team_data is None:
            team_data = {"pi_jobs": [], "edges": [], "stalls": [], "employees": [],
                         "source": source("team", "HCC team observability", "unavailable",
                                          "Team data could not be read.")}
        sources = [hermes_source, kanban_source, comms_source, pi_source, *pi_diagnostics, gpu_source, vllm_source,
                   systemd_source, team_data["source"]]
        # Activity is stamped on the team records before assembly: it needs the
        # vLLM endpoint to tell generation streams apart from unrelated sockets,
        # and it reports its own evidence quality as a source record.
        activity = collected(
            lambda: collect_activity(config, team_data["pi_jobs"], agents, metrics, epoch,
                                     tracker=self.activity_tracker),
            None)
        if activity is not None:
            sources.append(activity)
        # The activity pass ran after the team graph was assembled, so the ages the
        # graph reports are recomputed against its evidence now that it exists.
        team.sync_activity(agents, team_data["pi_jobs"], epoch, edges=team_data["edges"])
        for node in [*agents, *runs]:
            node.pop("task_fingerprint", None)
        correlate_pi_events(communications, team_data["pi_jobs"])
        comms_events = team_communications(comms_events, team_data["pi_jobs"], agents, epoch)
        # A preview of each recently active card's chronology, so opening a card on the
        # graph needs no second collector.  A card the preview does not list is not
        # absent: /task/history answers for any card the board knows.
        history = collected(partial(taskhistory.snapshot_history, config.hermes_home,
                                    config.bridge_jobs_dir, tasks, epoch,
                                    time.monotonic() + HISTORY_TIME_LIMIT), {})
        for entry in sources:
            if entry["status"] in {"available", "partial"}:
                self.source_success[entry["id"]] = now
            entry.setdefault("lastSuccessAt", self.source_success.get(entry["id"]))
            if entry["status"] != "available":
                if entry["id"] == "gpu":
                    entry.setdefault("missing", ["Some or all per-device utilization, VRAM, temperature and power"])
                    entry.setdefault("recommendation", "Verify nvidia-smi and, for a remote host, the existing SSH key and known_hosts.")
                elif entry["id"] == "systemd":
                    entry.setdefault("missing", ["System or user service state for unreported units"])
                    entry.setdefault("recommendation", "Verify the sidecar user can read service state through systemctl.")
                elif entry["id"] == "kanban":
                    entry.setdefault("missing", ["Some boards, cards or run records from native SQLite"])
                    entry.setdefault("limits", ["Board and per-snapshot task caps apply; each rich detail has its own section limits."])
                    entry.setdefault("recommendation", "Check the native board store if expected tasks are missing.")
                entry.setdefault("impact", "Sections that rely on this source may be incomplete.")
        return {
            "snapshot_version": SNAPSHOT_VERSION,
            "at": now, "agents": agents,
            "runs": sorted(runs, key=lambda node: node.get("updatedAt") or "", reverse=True)[:MAX_OUTPUT_AGENTS], "issues": issues[:40],
            "links": links, "events": (communications + technical)[:MAX_OUTPUT_EVENTS],
            "piAgents": pi_inventory, "piLinks": topology_links, "recentPi": recent_pi, "recentPiDelegation": recent_delegation,
            "tasks": tasks, "boards": boards, "usage": usage[:MAX_OUTPUT_USAGE], "gpus": gpus,
            "communications": comms_events,
            "services": services + pi_services, "metrics": metrics,
            "pi_jobs": team_data["pi_jobs"], "edges": team_data["edges"], "stalls": team_data["stalls"],
            "employees": team_data["employees"], "history": history,
            "sources": sources,
        }


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = MAX_THREADS

    def __init__(self, address, config):
        self.config = config
        self.snapshot = Snapshot(config)
        self.background = None
        self.slots = threading.BoundedSemaphore(MAX_THREADS)
        super().__init__(address, Handler)
        if self.snapshot.pi_web is not None:
            self.snapshot.pi_web.start()
        if config.history_dir is not None:
            self.background = BackgroundCollector(self.snapshot.load, interval=BACKGROUND_INTERVAL)
            self.background.start()

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(2.0)
        return request, address

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        # Request lines and stack traces may contain confidential local data.
        pass

    def server_close(self):
        super().server_close()
        if self.background is not None:
            self.background.close()
        self.snapshot.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "HermesCommandCenter"
    sys_version = ""

    def log_message(self, _format, *_args):
        pass

    def reply(self, status, body, *, allow_get=False):
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if allow_get:
            self.send_header("Allow", "GET")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        self.close_connection = True

    def send_error(self, code, message=None, explain=None):
        # The stdlib default reflects malformed request values as HTML.
        self.reply(code, b'{"error":"invalid_request"}')

    def authorization(self):
        try:
            token = bounded_read(self.server.config.token_file, 512).strip()
            if not token or any(byte < 33 or byte > 126 for byte in token):
                return HTTPStatus.SERVICE_UNAVAILABLE
        except (OSError, ValueError):
            return HTTPStatus.SERVICE_UNAVAILABLE
        headers = self.headers.get_all(AUTH_HEADER, [])
        if len(headers) != 1 or len(headers[0]) > 512:
            return HTTPStatus.UNAUTHORIZED
        if not hmac.compare_digest(token, headers[0].encode("latin-1")):
            return HTTPStatus.UNAUTHORIZED
        return HTTPStatus.OK

    def do_GET(self):
        split = urlsplit(self.path)
        route = split.path
        if route == "/health":
            self.reply(HTTPStatus.OK, json_body({"status": "ok", "runtime": {"sidecar": "hermes-command-center"},
                                                "pid": os.getpid()}))
        elif not (route == "/snapshot" or route == "/kanban/task" or route == "/kanban/board"
                 or route == "/task/history"
                 or route.startswith(("/history/", "/employee/"))):
            self.reply(HTTPStatus.NOT_FOUND, b'{"error":"not_found"}')
        else:
            auth = self.authorization()
            if auth == HTTPStatus.SERVICE_UNAVAILABLE:
                self.reply(auth, b'{"error":"authentication_unavailable"}')
            elif auth == HTTPStatus.UNAUTHORIZED:
                self.reply(auth, b'{"error":"unauthorized"}')
            else:
                try:
                    status, body = self.read_data(route, split.query)
                except SnapshotTooLarge:
                    self.reply(HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"snapshot_exceeds_size_budget"}')
                except (OSError, ValueError, sqlite3.Error):
                    self.reply(HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"source_unavailable"}')
                else:
                    self.reply(status, body)

    def read_data(self, route, query):
        if route == "/snapshot":
            try:
                board, profile = snapshot_filters(query)
            except ValueError:
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_filter"}'
            return HTTPStatus.OK, self.server.snapshot.filtered(board, profile)
        if route == "/kanban/board":
            if len(self.path) > 512:
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_board"}'
            try:
                parsed = parse_qs(query, strict_parsing=True, keep_blank_values=True,
                                  max_num_fields=1, errors="strict")
                (slug,) = parsed["slug"]
                if set(parsed) != {"slug"} or not BOARD_SLUG.fullmatch(slug):
                    raise ValueError
            except (KeyError, ValueError):
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_board"}'
            result, reason = read_kanban_board(self.server.config.hermes_home, slug,
                                              time.monotonic() + DB_TIME_LIMIT)
            if result is None:
                status = HTTPStatus.NOT_FOUND if reason == "unknown_board" else HTTPStatus.SERVICE_UNAVAILABLE
                return status, json_body({"error": "not_found" if status == HTTPStatus.NOT_FOUND else "source_unavailable",
                                          "reason": reason})
            body = json_body(result)
            if len(body) > MAX_SNAPSHOT_BYTES:
                raise SnapshotTooLarge
            return HTTPStatus.OK, body
        if route == "/task/history":
            # ?board=&id= names one card; the id is validated before it reaches a query,
            # and the board is matched against the registry, never opened by name alone.
            if len(self.path) > 2048:
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_card"}'
            try:
                parsed = parse_qs(query, strict_parsing=True, max_num_fields=3, errors="strict")
                (board,) = parsed["board"]
                (ident,) = parsed["id"]
                (cursor,) = parsed.get("cursor", [None])
                if set(parsed) - {"board", "id", "cursor"}:
                    raise ValueError
                taskhistory.decode_cursor(cursor)
            except (KeyError, ValueError):
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_card"}'
            card = taskhistory.reference(board, ident)
            if card is None:
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_card"}'
            board, _, task_id = card.partition(":")
            result, reason = taskhistory.task_history(
                self.server.config.hermes_home, self.server.config.bridge_jobs_dir, board, task_id,
                time.time(), time.monotonic() + HISTORY_TIME_LIMIT, cursor=cursor,
                pi_sessions=self.server.config.pi_sessions)
            if result is None:
                return HTTPStatus.NOT_FOUND, json_body({"error": "not_found", "reason": reason})
            body = json_body(result)
            if len(body) > MAX_SNAPSHOT_BYTES:
                raise SnapshotTooLarge
            return HTTPStatus.OK, body
        if route.startswith("/employee/"):
            name = route.removeprefix("/employee/")
            if "/" in name or not team.EMPLOYEE_NAME.fullmatch(name):
                return HTTPStatus.NOT_FOUND, b'{"error":"not_found"}'
            data = json.loads(self.server.snapshot.load())
            detail = team.employee_detail(self.server.config, name, data)
            if detail is None:
                return HTTPStatus.NOT_FOUND, b'{"error":"not_found"}'
            body = json_body(detail)
            if len(body) > MAX_SNAPSHOT_BYTES:
                raise SnapshotTooLarge
            return HTTPStatus.OK, body
        if route.startswith("/history/"):
            selected = route.removeprefix("/history/")
            if selected not in RANGES:
                return HTTPStatus.NOT_FOUND, b'{"error":"not_found"}'
            history = self.server.snapshot.history
            if history is None:
                return HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"history_unavailable"}'
            result = history.read(selected)
        else:
            # /kanban/task only: every other route is matched above by name, so no path
            # that was not admitted can fall through to the card reader.
            if len(self.path) > 512:
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_task_id"}'
            try:
                parsed = parse_qs(query, strict_parsing=True, max_num_fields=1, errors="strict")
                (key,) = parsed["id"]
            except (KeyError, ValueError):
                return HTTPStatus.BAD_REQUEST, b'{"error":"invalid_task_id"}'
            result = read_kanban_task(self.server.config.hermes_home, key, time.monotonic() + DB_TIME_LIMIT)
            if result is None:
                return HTTPStatus.NOT_FOUND, b'{"error":"not_found"}'
        body = json_body(result)
        if len(body) > MAX_SNAPSHOT_BYTES:
            raise SnapshotTooLarge
        return HTTPStatus.OK, body

    def refuse_method(self):
        self.reply(HTTPStatus.METHOD_NOT_ALLOWED, b'{"error":"method_not_allowed"}', allow_get=True)

    do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_CONNECT = do_TRACE = refuse_method


def snapshot_filters(query):
    """Parse and validate the optional ?board=&profile= filters for /snapshot."""
    if not query:
        return None, None
    values = parse_qs(query, strict_parsing=True, max_num_fields=2, errors="strict")
    if set(values) - {"board", "profile"}:
        raise ValueError("unknown filter parameter")

    def single(name):
        items = values.get(name)
        if items is None:
            return None
        if len(items) != 1 or not team.SNAPSHOT_FILTER_NAME.fullmatch(items[0]):
            raise ValueError("invalid filter value")
        return items[0]

    return single("board"), single("profile")


def main():
    with Server((HOST, PORT), Config.from_environment()) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
