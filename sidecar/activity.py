"""Executor activity taxonomy: exactly one programmatic state per executor.

``classify_node()`` is a pure function: a process tree, socket records, the
already-collected vLLM gauges, session-log ages and a projected job document go
in, one activity object comes out.  ``collect_activity()`` gathers that evidence
(only ``/proc``, ``ss``, ``/proc/net``, read-only JSON/JSONL mtimes and the vLLM
metrics the server already scraped) and stamps the result in place on the team
records.  No model call is involved anywhere, so the panel costs zero tokens.

Rule order is the contract; the first matching rule wins:

1. job closed                      -> unknown (honest: nothing is running)
2. bridge watchdog reports a stall -> suspected_stall
3. bridge queue is waiting         -> waiting_inference_slot
4. no live process for a job       -> unknown
5. own stream to the inference endpoint that is growing -> generating
6. child pi processes or delegated Pi jobs -> waiting_subagent (+nested tree)
7. other live child process        -> executing_command (cmdline, start time)
8. SYN-SENT socket to a non-endpoint host -> waiting_external
9. own stream open but idle        -> generating (no local work to report)
10. vLLM queue non-empty, own log silent (jobs only) -> waiting_inference_slot
11. session log fresh or turn open -> processing_context
12. idle ESTAB socket to a non-endpoint host -> waiting_external
13. otherwise                      -> unknown

Rule 6 covers a Hermes profile whose only visible children are its own Pi jobs,
and a profile whose worker family is invisible to this sandbox but whose Pi jobs
are open (those arrive through ``delegated`` and are listed as nested nodes).

An open socket to the inference endpoint is weaker than it looks: it stays open
while a tool runs and while a subagent works, so rule 5 only claims generating
when bytes actually arrived since the previous scrape.  A stream that is merely
open is still the best answer once the executor's own local work had its turn,
which is what rule 9 is for.

After a live rule matched, one overlay applies: if the executor is alive but its
last progress is older than ``activity_stall_s``, the state becomes
suspected_stall.  ``last_progress_ts`` is
``max(session jsonl mtime, runner.log mtime, watchdog last activity)``.

Known limits, reported in the source record instead of being hidden:
* vLLM request counters are engine-wide aggregates, so rule 10 can only ever be
  corroborating evidence for the executor that already has silent logs.
* Pi session JSONL approval/clarification markers do not exist in the log
  vocabulary (only ``active_agent`` and ``open-agents-state`` custom entries),
  so "waiting for approve/clarify" cannot be detected programmatically yet.
* A Hermes profile usually has no dedicated process (one gateway serves every
  profile) and ``/proc/<pid>/environ`` is unreadable under the sidecar's
  sandbox, so profile records are derived from their own Pi jobs and agent.log
  unless a real per-profile worker family is found.
"""

import ipaddress
import hashlib
import json
import os
import re
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from pi_integration import native_file

from team import (CMDLINE_LIMIT, LEAD_PROFILE, OPEN_PI_STATUSES, PROFILE_NAME, _boot_time,
                  _proc_parent_start, agent_log_age, safe_command)
from telemetry import bounded_read, label, number, source, timestamp, utc

ACTIVITY_STATES = ("generating", "processing_context", "executing_command", "waiting_subagent",
                   "waiting_inference_slot", "waiting_external", "suspected_stall", "unknown")
# pi_bridge/queue.py uses "waiting"/"running"; older documents used "queued".
QUEUE_WAIT_STATES = frozenset({"waiting", "queued", "pending"})
# pi_bridge/watchdog.py WATCHDOG_STATES, minus the non-stall ones.
STALL_WATCHDOG_STATES = frozenset({"suspected_stall", "diagnosing", "recovering", "needs_attention"})
DEFAULT_ACTIVITY_STALL_S = 600
DEFAULT_ACTIVITY_FRESH_S = 45

ANY_PI = "any"          # a Pi job owns its topmost pi process
NO_PI = None           # anything pi-shaped under this root is a subagent
MAX_DEPTH = 3
MAX_CHILDREN = 8
MAX_NESTED_TOTAL = 48
MAX_ROOTS = 32
DETAIL_LIMIT = 200
MAX_TREE_NODES = 4096
MAX_ENVIRON_READS = 4096
MAX_STREAMS = 512
MAX_FD_PIDS = 256
MAX_SS_BYTES = 1024 * 1024
SS_TIMEOUT = 2.0
SS_COMMAND = ("/usr/bin/ss", "ss", "/usr/sbin/ss")
ROSTER_TTL = 1.0
JOB_DOC_BYTES = 512 * 1024
MAX_SESSION_FILES = 16
SUBAGENT_HEAD_BYTES = 8 * 1024
SESSION_WINDOW_S = 120.0
JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,95}\Z")
JOB_RUNNER = "pi_bridge.runner"
TCP_STATES = {"01": "ESTAB", "02": "SYN-SENT", "03": "SYN-RECV", "04": "FIN-WAIT-1",
              "05": "FIN-WAIT-2", "06": "TIME-WAIT", "07": "CLOSE-WAIT", "08": "LAST-ACK",
              "09": "CLOSING", "0A": "LISTEN"}
SS_LINE = re.compile(r"^(?P<state>[A-Z][A-Z0-9\-]*)\s+\d+\s+\d+\s+(?P<local>\S+)\s+(?P<peer>\S+)"
                     r"(?:\s+(?P<rest>.*))?$")
SS_USER = re.compile(r"\(\"(?P<comm>[^\"]*)\",pid=(?P<pid>\d+),fd=(?P<fd>\d+)\)")
SS_INO = re.compile(r"\bino:(?P<ino>\d+)")
SS_BYTES = re.compile(r"\bbytes_received:(?P<value>\d+)")
SOCKET_LINK = re.compile(r"socket:\[(\d+)\]")


def activity_state(state, detail=None, since_ts=None, last_progress_ts=None, nested=None):
    """Build the activity object every executor record carries."""
    return {"state": state if state in ACTIVITY_STATES else "unknown",
            "detail": _detail(detail),
            "since_ts": since_ts,
            "last_progress_ts": last_progress_ts,
            "nested": list(nested or ())}


def _canonical(address):
    """Fold an IPv4-mapped IPv6 address back to IPv4.

    A dual-stack socket carries an IPv4 connection, and ``ss`` prints such a
    socket as plain IPv4, so the /proc/net readers have to report the same
    spelling.  This is not cosmetic on the interpreter the service runs: on
    Python 3.12 ``str()`` of a mapped address is ``::ffff:7f00:1`` while 3.11
    and 3.14 render ``::ffff:127.0.0.1``, and a mapped address never compares
    equal to the IPv4 object an endpoint is parsed into, which would silently
    hide endpoint streams and loopback sockets.
    """
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def endpoint_of(origin):
    """Normalise a MetricsOrigin, an http URL or a (host, port) pair for socket matching.

    The first element is an ``ipaddress`` object so that ``0.0.0.0``-style spellings
    and IPv6 brackets compare equal to what ``ss`` and ``/proc/net/tcp`` report.
    """
    if isinstance(origin, (tuple, list)) and len(origin) == 2:
        host, port = origin
    else:
        host, port = getattr(origin, "host", None), getattr(origin, "port", None)
        if host is None or port is None:
            # A bracketed IPv6 host contains colons, so it needs its own alternative
            # in the pattern; without it an IPv6 vLLM origin would silently lose the
            # endpoint and every socket rule would stop matching.
            match = re.match(r"https?://(\[[0-9a-fA-F:.]+\]|[^/:]+):(\d{1,5})", str(origin or ""))
            if not match:
                return None
            host, port = match.group(1), match.group(2)
    try:
        return (_canonical(ipaddress.ip_address(str(host).strip("[]"))), int(port))
    except (ValueError, TypeError):
        return None


def job_facts(document, now, job_id=None):
    """Project a raw bridge ``job.json`` onto the inputs classification needs."""
    document = document if isinstance(document, dict) else {}
    origin, queue = _mapping(document.get("origin")), _mapping(document.get("queue"))
    watchdog, last_run = _mapping(document.get("watchdog")), _mapping(document.get("last_run"))
    turns = [turn for turn in (document.get("turns") or ()) if isinstance(turn, dict)]
    turn = turns[-1] if turns else {}
    status = label(document.get("status")) or "unknown"
    is_open = status in OPEN_PI_STATUSES
    queued_at = timestamp(queue.get("queued_at")) or timestamp(queue.get("started_at"))
    return {
        "job_id": label(document.get("job_id")) or label(job_id),
        "profile": label(origin.get("profile")),
        "status": status,
        "open": is_open,
        "job_class": label(queue.get("class")) or label(document.get("job_class")),
        "queue_state": label(queue.get("state")),
        "queue_age_s": round(max(0.0, now - queued_at), 1) if queued_at and now >= queued_at else None,
        "watchdog_state": label(watchdog.get("state")),
        "watchdog_since": timestamp(watchdog.get("suspected_since")) or timestamp(watchdog.get("updated_at")),
        "watchdog_activity_ts": timestamp(watchdog.get("last_activity_at")),
        "updated_ts": timestamp(document.get("updated_at")),
        "started_ts": timestamp(document.get("created_at")) or timestamp(document.get("started_at")),
        "runner_pid": number(last_run.get("pid"), maximum=2 ** 31),
        "pi_pid": number(turn.get("pi_pid"), maximum=2 ** 31),
        "pi_start": number(turn.get("pi_start"), maximum=2 ** 62),
        "active_turn": is_open and bool(turns) and turn.get("finished_at") is None,
        "cwd": _clean_text(document.get("cwd"), 512),
        "session_file": _clean_text(document.get("pi_session_file"), 512),
        "session_id": label(document.get("pi_session_id")),
    }


def classify_node(*, tree, root_pids, children=None, streams=(), endpoint=None, vllm=None,
                  jsonl_ages=None, child_jsonl_ages=None, subagent_names=None, delegated=(),
                  fallback_ts=(), job=None, fresh_s, stall_s, now, own_pi=ANY_PI, depth=0,
                  budget=None):
    """Classify one executor scope into exactly one activity state.

    ``tree`` maps pid to ``(ppid, start_ts, cmdline)``; ``streams`` are socket
    records (state, laddr, lport, raddr, rport, pid, growth, bytes_received);
    ``jsonl_ages`` are seconds-old readings for the executor's own session logs;
    ``delegated`` pre-classified children stand in for children we cannot see as
    processes (a Hermes profile's open Pi jobs); ``job`` is a ``job_facts()``
    projection, or ``None`` for a Hermes profile.
    """
    tree = tree if isinstance(tree, dict) else {}
    children = children if isinstance(children, dict) else _children_of(tree)
    streams = [item for item in (streams or ()) if isinstance(item, dict)]
    endpoint = endpoint_of(endpoint) if endpoint is not None else None
    roots = [pid for pid in (root_pids or ()) if pid in tree][:MAX_ROOTS]
    own, nested = _scope(tree, children, roots, own_pi)
    progress_ts = _freshest(jsonl_ages, fallback_ts, now)
    progress_iso = utc(progress_ts)
    vllm = vllm if isinstance(vllm, dict) else {}
    fresh_s = max(1, int(fresh_s))
    stall_s = max(1, int(stall_s))
    age = _min_age(jsonl_ages)

    def entry(state, detail, since_ts=None, nested_nodes=None):
        start = utc(_start_of(tree, roots[0])) if roots else None
        return activity_state(state, detail, since_ts or start, progress_iso, nested_nodes)

    def stalled(state, detail, since_ts=None, nested_nodes=None):
        """Rule overlay: a live executor that stopped progressing is stuck."""
        if (state in {"generating", "processing_context", "executing_command", "waiting_external"}
                and progress_ts is not None and now - progress_ts > stall_s):
            return activity_state("suspected_stall",
                                  f"no progress for {round(now - progress_ts, 1)}s",
                                  progress_iso, progress_iso, nested_nodes)
        return entry(state, detail, since_ts, nested_nodes)

    if job is not None and not job.get("open"):
        return entry("unknown", f"job {job.get('status') or 'unknown'} is not running")
    if job is not None and job.get("watchdog_state") in STALL_WATCHDOG_STATES:
        return entry("suspected_stall",
                     f"bridge watchdog state {job['watchdog_state']}",
                     utc(job.get("watchdog_since")) or progress_iso)
    if job is not None and (job.get("queue_state") in QUEUE_WAIT_STATES
                            or job.get("status") == "queued"):
        age_s = job.get("queue_age_s")
        detail = f"queued for an inference slot ({float(age_s):.1f}s)" if age_s is not None \
            else "queued for an inference slot"
        if job.get("job_class"):
            detail = f"{detail}, class {job['job_class']}"
        return entry("waiting_inference_slot", detail,
                     utc(now - age_s) if age_s is not None else None)
    if not roots:
        if job is not None:
            return activity_state("unknown", "no live process for this job", None, progress_iso)
        # A Hermes profile normally has no process of its own (its workers are
        # threads, and their environment may be unreadable here).  Its open Pi
        # jobs are then the only visible work it is waiting on.
        nodes = [_nested_entry(f"pi_job:{item.get('job_id')}", item.get("task"),
                               item.get("activity")) for item in (delegated or ())[:MAX_CHILDREN]]
        if nodes:
            detail = f"{len(delegated)} open Pi job(s)" + (
                "" if len(nodes) == len(delegated)
                else f", {len(nodes)} shown (cap {MAX_CHILDREN})")
            return entry("waiting_subagent", detail, progress_iso, nodes)
    else:
        # Rule 5: the executor's own stream to the inference endpoint, but only
        # bytes that actually arrived prove generation.  A stream that is merely
        # open stays open while a tool or a subagent works, so it is remembered
        # and reported by rule 9 once the local rules had their turn.
        host, port = endpoint
        own_streams = [item for item in (streams or ())
                       if item.get("pid") in own and item.get("state") == "ESTAB"
                       and _at_endpoint(item, endpoint)]
        growing = [item for item in own_streams if number(item.get("growth"))]
        idle_stream = None
        if growing:
            stream = max(growing, key=lambda item: (number(item.get("growth")) or 0,
                                                    number(item.get("rport")) or 0))
            detail = (f"inference stream {host}:{port} growing "
                      f"(+{number(stream.get('growth'))}B since last scrape)")
            return stalled("generating", detail, utc(_start_of(tree, stream.get("pid"))))
        if own_streams:
            idle_stream = max(own_streams, key=lambda item: number(item.get("rport")) or 0)
        # Rules 7-9 and 12 need the process scope, so they live in this branch.
        nested_nodes = _nested_nodes(
            nested, tree=tree, children=children, streams=streams, endpoint=endpoint, vllm=vllm,
            child_jsonl_ages=child_jsonl_ages if child_jsonl_ages is not None else jsonl_ages,
            subagent_names=subagent_names, delegated=delegated, fresh_s=fresh_s, stall_s=stall_s,
            now=now, depth=depth, budget=budget)
        if nested_nodes:
            total = len(nested) + len(delegated)
            noun = "delegated worker(s)" if nested else "open Pi job(s)"
            since = min((_start_of(tree, pid) for pid in nested[:MAX_CHILDREN]), default=None)
            detail = (f"{total} {noun}" if len(nested_nodes) == total
                      else f"{len(nested_nodes)} of {total} {noun} shown "
                           f"(depth {MAX_DEPTH}, cap {MAX_CHILDREN}/{MAX_NESTED_TOTAL})")
            return entry("waiting_subagent", detail,
                         utc(since) if since else progress_iso, nested_nodes)
        commands = [pid for pid in own
                    if pid not in set(roots) and not _is_pi(_cmdline(tree, pid))
                    and JOB_RUNNER not in _cmdline(tree, pid)]
        if commands:
            newest = max(commands, key=lambda pid: (_start_of(tree, pid) or 0.0, pid))
            return stalled("executing_command", safe_command(_cmdline(tree, newest)) or "child process",
                           utc(_start_of(tree, newest)))
        external = _external_streams(streams, own, endpoint, connect=True)
        if external:
            return stalled("waiting_external", _external_detail(external),
                           utc(_start_of(tree, external[0].get("pid"))))
        # A persistent HTTP socket alone does not prove token generation. Corroborate
        # it with recent executor progress and an active inference request.
        if idle_stream is not None and age is not None and age <= fresh_s and number(vllm.get("running")):
            return stalled("generating", f"inference endpoint {host}:{port}; recent session progress",
                           progress_iso)
    # vLLM gauges are fleet-wide, so they only decide the slot question for a job
    # that shows no local work of its own.
    if job is not None and number(vllm.get("waiting")) and (age is None or age > fresh_s):
        return entry("waiting_inference_slot",
                     f"{vllm.get('waiting')} request(s) waiting in the engine queue", progress_iso)
    if (job is not None and job.get("active_turn")) or (age is not None and age <= fresh_s):
        name = _freshest_name(jsonl_ages)
        detail = (f"{name} updated {float(age):.1f}s ago" if name and age is not None
                  else "turn is open, no inference stream")
        return stalled("processing_context", detail, progress_iso)
    external = _external_streams(streams, own, endpoint, connect=False)
    if external:
        return stalled("waiting_external", _external_detail(external),
                       utc(_start_of(tree, external[0].get("pid"))))
    return activity_state("unknown", "no live activity evidence", None, progress_iso)


class ActivityTracker:
    """Cross-scrape memory: socket growth baselines and the worker roster."""

    def __init__(self, clock=time.monotonic, roster_ttl=ROSTER_TTL):
        self.clock = clock
        self.roster_ttl = max(0.0, float(roster_ttl))
        self._received = {}
        self._roster = None
        self._roster_at = 0.0
        self._states = {}

    def stamp(self, key, activity, epoch):
        """Keep transition times stable without carrying stale states over missing evidence."""
        previous = self._states.get(key)
        state = activity.get("state")
        evidence = activity.get("since_ts")
        identity = (state, activity.get("detail") if state == "executing_command" else None,
                    evidence if state == "executing_command" else None)
        if state == "unknown":
            since = None
        elif previous and previous[0] == identity:
            since = previous[1]
        else:
            since = (evidence if state in {"executing_command", "waiting_inference_slot", "suspected_stall"}
                     and timestamp(evidence) is not None else utc(epoch))
        activity["since_ts"] = since
        self._states[key] = (identity, since)
        return activity

    def retain(self, keys):
        self._states = {key: value for key, value in self._states.items() if key in keys}

    def growth(self, streams):
        """Attach per-scrape byte growth to socket records (baseline on first scrape).

        ``None`` growth means "not measurable" (first scrape after a restart, or
        no byte counters), which callers read as "the stream exists" instead of
        inventing a rate.
        """
        current, result = {}, []
        for item in streams or ():
            key = (item.get("pid"), item.get("laddr"), number(item.get("lport")),
                   item.get("raddr"), number(item.get("rport")))
            received = number(item.get("bytes_received"))
            previous = self._received.get(key)
            growth = (received - previous if received is not None and previous is not None
                      and received >= previous else None)
            if received is not None:
                current[key] = received
            result.append({**item, "growth": growth})
        self._received = current
        return result

    def roster(self, scan):
        """Cache the /proc walk; the tree and the HERMES_HOME buckets come from it."""
        if self._roster is not None and self.clock() - self._roster_at < self.roster_ttl:
            return self._roster
        snapshot = scan()
        self._roster = snapshot if isinstance(snapshot, dict) else {}
        self._roster_at = self.clock()
        return self._roster


@dataclass
class ActivitySources:
    """Injectable read-only evidence readers; ``default(config)`` binds real ones."""

    scan: object = None          # () -> {"tree":…, "homes":…, "attribution":…}
    streams: object = None       # () -> socket records, may raise
    fallback_streams: object = None   # (pids) -> socket records without pids
    job_document: object = None  # (job_id) -> dict, may raise
    job_log_age: object = None   # (job_id, now) -> seconds or None
    session_ages: object = None  # (cwd, session_id, started_ts, now, session_file) -> dict
    worker_roster: object = None  # (hermes_home, profiles, homes) -> {profile: pids}
    profile_log_age: object = None  # (profile, now) -> seconds or None
    child_process_session: object = None  # (pid, expected_start, deadline) -> private session identity or None
    extra: dict = field(default_factory=dict)

    @classmethod
    def default(cls, config):
        hermes_home = Path(getattr(config, "hermes_home", Path.home() / ".hermes"))
        bridge = getattr(config, "pi_bridge_home", None)
        sessions = getattr(config, "pi_sessions", None)
        scanner = ProcScanner()
        return cls(
            scan=scanner.snapshot,
            streams=read_ss_streams,
            fallback_streams=read_proc_net_streams,
            job_document=(lambda job_id: read_job_document(bridge, job_id)) if bridge else None,
            job_log_age=(lambda job_id, now: file_age(
                Path(bridge) / "jobs" / job_id / "runner.log", now)) if bridge else None,
            session_ages=(lambda cwd, session_id, started, now, session_file: session_ages(
                sessions, cwd, session_id, started, now, session_file)) if sessions else None,
            worker_roster=roster_by_profile,
            profile_log_age=lambda profile, now: agent_log_age(hermes_home, profile, now),
            child_process_session=read_child_process_session,
        )


def collect_activity(config, pi_jobs, agents, vllm_metrics, epoch, sources=None, tracker=None):
    """Stamp an ``activity`` object on every Pi job and profile node in place.

    Mutates ``pi_jobs`` and ``agents`` before the snapshot is assembled and
    returns the ``sources[]`` record that describes evidence quality.
    """
    sources = sources or ActivitySources.default(config)
    tracker = tracker if tracker is not None else ActivityTracker()
    fresh_s = max(1, int(getattr(config, "activity_fresh_s", DEFAULT_ACTIVITY_FRESH_S)))
    stall_s = max(1, int(getattr(config, "activity_stall_s", DEFAULT_ACTIVITY_STALL_S)))
    endpoint = endpoint_of(getattr(config, "vllm_origin", None))
    hermes_home = Path(getattr(config, "hermes_home", Path.home() / ".hermes"))
    missing, limits = [], [
        "nested subagent trees: depth "
        f"{MAX_DEPTH}, {MAX_CHILDREN} children, {MAX_NESTED_TOTAL} nodes per executor",
        "vLLM request counters are engine-wide aggregates without session identifiers",
        "session logs carry no approve/clarify markers, so waiting on a human is not detectable",
    ]

    snapshot = _call(sources.scan, default=None) or {}
    tree = snapshot.get("tree") if isinstance(snapshot.get("tree"), dict) else {}
    attribution = snapshot.get("attribution") or "unavailable"
    if attribution == "unavailable":
        missing.append("process tree (/proc is not readable)")
    children = _children_of(tree)
    btime, hertz = _boot_time()

    streams, socket_mode = _streams(sources, _fd_candidates(tree))
    streams = tracker.growth(streams)
    if socket_mode == "none":
        missing.append("socket attribution (ss and /proc/net are not readable)")
    elif socket_mode == "ss-unattributed":
        missing.append("per-process socket ownership (sockets are listed without owners)")
    elif socket_mode == "proc-net":
        missing.append("per-process socket ownership (ss unavailable, /proc/net fallback)")

    vllm = vllm_metrics if isinstance(vllm_metrics, dict) else {}
    if not vllm_metrics:
        missing.append("vLLM metrics")

    profiles = [node.get("profile") for node in (agents or ())
                if isinstance(node, dict) and node.get("kind") == "profile" and node.get("profile")]
    roots_by_profile = {}
    if sources.worker_roster is not None and attribution != "unavailable":
        roster, error = _call(sources.worker_roster, hermes_home, profiles,
                              snapshot.get("homes") or {}, default=None, error=True)
        if not error:
            for name, pids in (roster or {}).items():
                roots_by_profile[name] = sorted(pids, key=lambda pid: -(_start_of(tree, pid) or 0.0))
            if attribution in ("blocked", "partial") and not any(roots_by_profile.values()):
                reason = ("every /proc/<pid>/environ read was denied" if attribution == "blocked"
                          else "no worker family matched a profile HERMES_HOME")
                missing.append(f"per-profile process attribution ({reason})")
                limits.append("Hermes profiles are usually threads of one gateway process, so "
                              "profile activity is derived from their Pi jobs and agent.log")

    jobs = []
    for record in pi_jobs or ():
        if not isinstance(record, dict):
            continue
        facts = _job_projection(record, sources, epoch, missing)
        roots = _job_roots(facts, tree, btime, hertz)
        evidence = _call(sources.session_ages, facts.get("cwd"), facts.get("session_id"),
                         facts.get("started_ts"), epoch, facts.get("session_file"), default={}) or {}
        own = dict(evidence.get("own") or {})
        # The bridge's runner.log moves whenever the job does (tool output, retries,
        # turn bookkeeping), so it counts as progress even when the session log is quiet.
        runner_age = (_call(sources.job_log_age, facts.get("job_id"), epoch, default=None)
                      if facts.get("job_id") else None)
        if runner_age is not None:
            own["runner.log"] = runner_age
        jobs.append({"record": record, "facts": facts, "roots": roots, "own": own,
                     "children": evidence.get("children") or {},
                     "names": evidence.get("names") or {}, "child_sessions": evidence.get("child_sessions") or [],
                     "child_session_files": evidence.get("child_session_files") or [],
                     "child_sessions_limited": bool(evidence.get("child_sessions_limited"))})
    child_evidence_deadline = time.monotonic() + 0.25
    child_evidence_cache = {}
    pending_jobs = {node.get("jobId") for node in agents if node.get("kind") == "subagent"
                    and node.get("call_pending") and node.get("task_fingerprint")}
    for item in jobs:
        item["record"]["activity"] = classify_node(
            tree=tree, root_pids=item["roots"], children=children, streams=streams,
            endpoint=endpoint, vllm=vllm, jsonl_ages=item["own"], child_jsonl_ages=item["children"],
            subagent_names=item["names"], fallback_ts=_job_progress(item["facts"]), job=item["facts"],
            fresh_s=fresh_s, stall_s=stall_s, now=epoch, own_pi=ANY_PI, budget={"total": 0})
        if item["facts"].get("open") and item["record"].get("job_id") in pending_jobs:
            complete = not item["child_sessions_limited"]
            for path in item.get("child_session_files") or ():
                if time.monotonic() >= child_evidence_deadline or len(child_evidence_cache) >= 64:
                    missing.append("Subagent task matching reached its 4 MiB / 250 ms read budget")
                    complete = False
                    break
                if path not in child_evidence_cache:
                    child_evidence_cache[path] = subagent_session_evidence(path)
                evidence = child_evidence_cache[path]
                if evidence is not None:
                    item["child_sessions"].append(evidence)
                else:
                    complete = False
            if not complete:
                item["child_sessions"] = []
        # Process ownership stays private. The public nested taxonomy retains its
        # original seven fields; the matcher receives the verified scope separately.
        _, child_pids = _scope(tree, children, item["roots"], ANY_PI)
        process_evidence = {f"pid:{pid}": {"pid": pid, "alive": True,
                            "started_at": utc(_start_of(tree, pid)), "sibling_count": len(child_pids)}
                            for pid in child_pids[:MAX_CHILDREN]}
        if (len(child_pids) == 1 and item["facts"].get("open")
                and item["record"].get("job_id") in pending_jobs and time.monotonic() < child_evidence_deadline):
            pid = child_pids[0]
            process_evidence[f"pid:{pid}"]["session_identity"] = _call(
                sources.child_process_session, pid, _start_of(tree, pid), child_evidence_deadline, default=None)
        correlate_subagent_activity(agents, item["record"], item["child_sessions"],
                                    process_evidence=process_evidence, deadline=child_evidence_deadline)

    by_profile = {}
    for item in jobs:
        name = item["facts"].get("profile") or label(item["record"].get("profile"))
        if name and item["record"].get("open"):
            by_profile.setdefault(name, []).append(item["record"])
    for node in agents or ():
        if not isinstance(node, dict) or node.get("kind") != "profile":
            continue
        name = node.get("profile")
        log_age = _call(sources.profile_log_age, name, epoch, default=None)
        ages = {f"agent.log": log_age} if log_age is not None else {}
        node["activity"] = classify_node(
            tree=tree, root_pids=roots_by_profile.get(name) or [], children=children,
            streams=streams, endpoint=endpoint, vllm=vllm, jsonl_ages=ages,
            delegated=by_profile.get(name) or [], fallback_ts=(), job=None,
            fresh_s=fresh_s, stall_s=stall_s, now=epoch, own_pi=NO_PI, budget={"total": 0})

    if tracker is not None:
        keys = set()
        for record in [*pi_jobs, *(node for node in agents if node.get("kind") == "profile"
                                  or (node.get("kind") == "subagent" and node.get("process_evidence")))]:
            key = (f"profile:{record['profile']}" if record.get("kind") == "profile" and record.get("profile")
                   else record.get("id") or f"pi_job:{record.get('job_id')}")
            if isinstance(record.get("activity"), dict):
                tracker.stamp(key, record["activity"], epoch)
                keys.add(key)
        tracker.retain(keys)

    states, classified, closed = {}, 0, 0
    for item in jobs:
        if item["facts"].get("open"):
            state = item["record"]["activity"]["state"]
            states[state] = states.get(state, 0) + 1
            classified += 1
        else:
            closed += 1
    for node in agents or ():
        if isinstance(node, dict) and node.get("kind") == "profile" and "activity" in node:
            states[node["activity"]["state"]] = states.get(node["activity"]["state"], 0) + 1
            classified += 1
    detail = (f"{classified} running executor(s): "
              + (", ".join(f"{state}={count}" for state, count in sorted(states.items()))
                 if classified else "nothing open"))
    if closed:
        detail += f"; {closed} closed job(s) left unclassified"
    status = ("unavailable" if not tree and not streams else
              "partial" if missing else "available")
    entry = source("team-activity", "Executor Activity", status, detail[:DETAIL_LIMIT])
    entry["missing"] = missing[:6]
    entry["limits"] = limits
    entry["recommendation"] = ("States come from /proc, ss, log mtimes and vLLM metrics; missing "
                               "evidence degrades to a narrower state, never to a guess.")
    return entry


# Evidence readers.  Every one of them is read-only and bounded.

class ProcScanner:
    """One bounded /proc walk shared by the tree and the per-profile roster."""

    def __init__(self, ttl=ROSTER_TTL, clock=time.monotonic):
        self.ttl = ttl
        self.clock = clock
        self._cached = None
        self._at = 0.0

    def snapshot(self):
        if self._cached is not None and self.clock() - self._at < self.ttl:
            return self._cached
        self._cached = read_process_snapshot()
        self._at = self.clock()
        return self._cached

    def tree(self):
        return self.snapshot().get("tree") or {}


def read_process_snapshot(max_nodes=MAX_TREE_NODES, environ_limit=MAX_ENVIRON_READS):
    """Read the pid tree and, where permitted, HERMES_HOME buckets in one pass.

    ``attribution`` reports honestly whether per-profile attribution was possible:
    "ok" (readable), "partial" (some processes unreadable), "blocked" (every
    environ read was denied, which is what the sidecar sandbox does) or
    "unavailable" (/proc itself is not readable).
    """
    tree, homes = {}, {}
    btime, hertz = _boot_time()
    try:
        entries = list(os.scandir("/proc"))
    except OSError:
        return {"tree": {}, "homes": {}, "attribution": "unavailable"}
    effective_uid = os.geteuid()
    denied = readable = 0
    environ_reads = 0
    for entry in entries:
        if not entry.name.isdigit() or len(tree) >= max_nodes:
            continue
        pid = int(entry.name)
        try:
            if effective_uid and entry.stat().st_uid != effective_uid:
                continue
            parent_start = _proc_parent_start(pid, btime, hertz)
            if parent_start[0] == 0 and pid != 1:
                continue
            cmdline = Path("/proc", entry.name, "cmdline").read_bytes()
        except OSError:
            continue
        text = cmdline.replace(b"\0", b" ").decode("utf-8", "replace").strip()[:CMDLINE_LIMIT]
        tree[pid] = (parent_start[0], parent_start[1], text)
        if environ_reads < environ_limit:
            environ_reads += 1
            home = _hermes_home_of(pid)
            if home is _DENIED:
                denied += 1
            elif home is not None:
                readable += 1
                homes.setdefault(home, []).append(pid)
    if not tree:
        attribution = "unavailable"
    elif denied and not readable:
        attribution = "blocked"
    elif denied:
        attribution = "partial"
    else:
        attribution = "ok"
    return {"tree": tree, "homes": homes, "attribution": attribution}


_DENIED = object()


def _hermes_home_of(pid):
    """HERMES_HOME of a process, or _DENIED when the read was refused."""
    try:
        environ = Path("/proc", str(pid), "environ").read_bytes()
    except OSError:
        return _DENIED
    marker = b"HERMES_HOME="
    for chunk in environ.split(b"\0"):
        if chunk.startswith(marker):
            value = chunk[len(marker):].decode("utf-8", "replace")
            return value if 0 < len(value) <= 512 and "\x00" not in value else None
    return None


def roster_by_profile(hermes_home, profiles, homes):
    """Map profile names to worker pids using the HERMES_HOME buckets of one scan.

    An empty result means nothing was attributable, which ``collect_activity``
    reports through the scan's own attribution state.
    """
    home = Path(hermes_home)
    result = {}
    for name in profiles or ():
        profile = label(name)
        if profile is None or not PROFILE_NAME.fullmatch(profile):
            continue
        expected = str(home) if profile == LEAD_PROFILE else str(home / "profiles" / profile)
        result[profile] = tuple(homes.get(expected) or ())
    return result


def ss_command():
    """Resolve the ss binary; raises OSError when it is unavailable."""
    for candidate in SS_COMMAND:
        if Path(candidate).is_file():
            return candidate
    raise OSError("ss is not installed")


def read_ss_streams():
    """Parse ``ss -tnpie`` into socket records (raises when ss is unavailable)."""
    process = subprocess.run([ss_command(), "-tnpie"], capture_output=True, text=False,
                             timeout=SS_TIMEOUT, check=False)
    if not process.stdout:
        raise OSError(f"ss exited with {process.returncode}")
    return parse_ss_streams(process.stdout[:MAX_SS_BYTES].decode("utf-8", "replace"))


def read_proc_net_streams(pids):
    """Socket records from /proc/net/tcp{,6}; pids need readable /proc/<pid>/fd."""
    owners = socket_owners(pids)
    records = []
    for name, family in (("tcp", 4), ("tcp6", 10)):
        try:
            text = Path("/proc/net", name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for row in parse_proc_net_tcp(text, family):
            pid = owners.get(row["ino"])
            if pid is None:
                continue
            records.append({**row, "pid": pid})
            if len(records) >= MAX_STREAMS:
                return records
    return records


def socket_owners(pids):
    """Map socket inodes to pids; empty when fd links are not readable."""
    owners = {}
    for pid in pids or ():
        pid = number(pid, maximum=2 ** 31)
        if not pid:
            continue
        try:
            descriptors = os.scandir(Path("/proc", str(pid), "fd"))
        except OSError:
            continue
        with descriptors as stream:
            for index, descriptor in enumerate(stream):
                if index >= 2048:
                    break
                try:
                    target = os.readlink(descriptor.path)
                except OSError:
                    continue
                match = SOCKET_LINK.fullmatch(target or "")
                if match:
                    owners.setdefault(int(match.group(1)), int(pid))
    return owners


def parse_ss_streams(text):
    """Parse ``ss -tnpie`` output; one record per process sharing a socket."""
    records, pending = [], []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        if line[0] in " \t":
            match = SS_BYTES.search(line)
            if match and pending:
                value = int(match.group("value"))
                for item in pending:
                    item["bytes_received"] = value
            continue
        if line[:5].strip().lower() == "state":
            continue
        match = SS_LINE.match(line.strip())
        if not match:
            continue
        local = _split_address(match.group("local"))
        peer = _split_address(match.group("peer"))
        if not local or not peer:
            continue
        rest = match.group("rest") or ""
        inode = SS_INO.search(rest)
        pids = [int(item.group("pid")) for item in SS_USER.finditer(rest)] or [None]
        pending = []
        for pid in pids:
            records.append({"state": match.group("state"), "laddr": local[0], "lport": local[1],
                            "raddr": peer[0], "rport": peer[1], "pid": pid,
                            "ino": int(inode.group("ino")) if inode else None,
                            "bytes_received": None})
            pending.append(records[-1])
        if len(records) >= MAX_STREAMS:
            break
    return records


def parse_proc_net_tcp(text, family=4):
    """Parse a /proc/net/tcp{,6} table (hex addresses, little-endian per group)."""
    records = []
    for line in (text or "").splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10:
            continue
        local = _split_hex_address(fields[1], family)
        peer = _split_hex_address(fields[2], family)
        state = TCP_STATES.get(fields[3].upper())
        inode = number(fields[9], maximum=2 ** 63)
        if not local or not peer or not state or inode is None:
            continue
        records.append({"state": state, "laddr": local[0], "lport": local[1],
                        "raddr": peer[0], "rport": peer[1], "ino": int(inode),
                        "pid": None, "bytes_received": None})
        if len(records) >= MAX_STREAMS:
            break
    return records


def read_job_document(bridge_home, job_id):
    """Read one bridge job document, guarded against path traversal."""
    identifier = label(job_id)
    if bridge_home is None or identifier is None or not JOB_ID.fullmatch(identifier):
        raise ValueError("Invalid job id")
    document = json.loads(bounded_read(Path(bridge_home) / "jobs" / identifier
                                       / "job.json", JOB_DOC_BYTES)
                          .decode("utf-8", "replace"))
    if not isinstance(document, dict):
        raise ValueError("job.json is not an object")
    return document


def file_age(path, now):
    try:
        return max(0.0, round(now - Path(path).stat().st_mtime, 1))
    except OSError:
        return None


def session_dir_name(cwd):
    """Mirror pi's session directory encoding for a working directory."""
    encoded = re.sub(r"[/\\:]", "-", re.sub(r"^[/\\]", "", str(cwd or "")))
    return f"--{encoded}--" if encoded else None


def session_ages(sessions_root, cwd, session_id=None, started_ts=None, now=None, session_file=None):
    """Session-log evidence for one Pi job: its own jsonl plus subagent jsonl files.

    The job document sometimes carries the exact session file; when it points
    inside the sessions root it wins over matching by name, which is the fallback
    for jobs that only record a session id or a working directory.  Subagent logs
    are collected in both cases, because a delegated subagent writes next to the
    session it was spawned from, not next to the parent's newest file.
    """
    now = time.time() if now is None else now
    root = Path(sessions_root) if sessions_root else None
    own, children, names, child_session_files = {}, {}, {}, []
    child_sessions_limited = False
    exact = None
    if root is not None and session_file:
        path = Path(session_file)
        try:
            path.relative_to(root)
        except ValueError:
            path = None
        if path is not None and file_age(path, now) is not None:
            exact = path
    directory = (exact.parent if exact is not None else
                 (Path(sessions_root) / session_dir_name(cwd) if cwd and sessions_root else None))
    if directory is None:
        return {"own": {}, "children": {}, "names": ()}
    if exact is not None:
        # The bridge pinned this job's own session file.  Its subagents still live
        # next to it, so the nested directory has to be read here as well; an early
        # return used to leave running subagents with no evidence at all, which
        # showed up as a nested node stuck in "unknown".
        own[exact.name] = file_age(exact, now)
    else:
        if not directory.is_dir():
            return {"own": {}, "children": {}, "names": ()}
        files = _jsonl_files(directory)
        if session_id:
            matched = [path for path in files if session_id in path.name]
        else:
            matched = files[:1]  # newest session of this working directory
        for path in matched[:MAX_SESSION_FILES]:
            age = file_age(path, now)
            if age is not None:
                own[path.name] = age
    nested = directory / "subagents"
    if nested.is_dir():
        window = (started_ts - SESSION_WINDOW_S) if started_ts is not None else None
        fresh = [path for path in _jsonl_files(nested)
                 if window is None or _mtime(path) >= window]
        child_sessions_limited = len(fresh) > MAX_SESSION_FILES
        for path in fresh[:MAX_SESSION_FILES]:
            age = file_age(path, now)
            if age is not None:
                children[path.name] = age
            names[_session_name(path) or path.name] = age
            child_session_files.append(path)
    return {"own": own, "children": children, "names": names, "child_session_files": child_session_files,
            "child_sessions_limited": child_sessions_limited}


def subagent_session_evidence(path):
    """Private bounded evidence: session header and first explicit user task, never output."""
    try:
        with native_file(path.parent, path.name) as stream:
            head = stream.read(64 * 1024)
        lines = head.splitlines()
        if not lines:
            return None
        header = json.loads(lines[0])
        if not isinstance(header, dict) or header.get("type") != "session":
            return None
        session_id, started = label(header.get("id")), timestamp(header.get("timestamp"))
        if session_id is None or started is None:
            return None
        for line in lines[1:]:
            row = json.loads(line)
            message = row.get("message") if isinstance(row, dict) else None
            if not isinstance(message, dict) or message.get("role") != "user":
                continue
            content = message.get("content")
            text = content if isinstance(content, str) else "\n".join(
                part["text"] for part in content if isinstance(part, dict)
                and part.get("type") == "text" and isinstance(part.get("text"), str)) if isinstance(content, list) else ""
            if not text or len(text) > 18 * 1024:
                return None
            return {"session_id": session_id, "started_at": started, "first_user_text": text,
                    "session_path": str(path.resolve())}
    except (OSError, ValueError, RecursionError):
        return None
    return None


def read_child_process_session(pid, expected_start, deadline):
    """Read this live child's --session or open transcript FD; never infer from task/time.

    The process tree's display cmdline is truncated and has lost argv boundaries.
    Re-read bounded NUL argv and at most 64 FD symlink targets, rejecting repeated
    options or PID reuse. No FD contents, environment, prompts or raw argv escape.
    """
    if type(pid) is not int or not 1 <= pid < 2 ** 31 or expected_start is None or time.monotonic() >= deadline:
        return None
    try:
        btime, hertz = _boot_time()
        before = _proc_parent_start(pid, btime, hertz)[1]
        if before is None or abs(before - expected_start) > 0.0001:
            return None
        root = Path("/proc") / str(pid)
        raw = bounded_read(root / "cmdline", 16 * 1024)
        if not raw.endswith(b"\0"):
            return None
        argv = [part.decode("utf-8", "strict") for part in raw[:-1].split(b"\0")]
        if not argv or not _is_pi(" ".join(argv[:3])):
            return None
        values = []
        for index, value in enumerate(argv[1:], 1):
            if value == "--":
                break
            if value == "--session":
                if index + 1 >= len(argv) or argv[index + 1].startswith("-"):
                    return None
                values.append(argv[index + 1])
            elif value.startswith("--session="):
                values.append(value[len("--session="):])
        if len(values) > 1 or (values and (not values[0] or len(values[0]) > 4096)):
            return None
        identity = {}
        if values:
            value = values[0]
            if "/" in value or "\\" in value or value.endswith(".jsonl"):
                path = Path(value)
                if not path.is_absolute():
                    path = Path(os.readlink(root / "cwd")) / path
                identity["session_path"] = str(path.resolve())
            else:
                identifier = label(value)
                if identifier is None:
                    return None
                identity["session_id"] = identifier
        paths, complete = set(), True
        try:
            with os.scandir(root / "fd") as entries:
                for index, entry in enumerate(entries):
                    if index >= 64 or time.monotonic() >= deadline:
                        complete = False
                        break
                    try:
                        target = os.readlink(root / "fd" / entry.name)
                    except OSError:
                        complete = False
                        continue
                    if len(target) <= 4096 and target.endswith(".jsonl") and Path(target).is_absolute():
                        paths.add(str(Path(target).resolve()))
        except OSError:
            complete = False
        identity.update(fd_paths=sorted(paths), fd_complete=complete)
        after = _proc_parent_start(pid, btime, hertz)[1]
        return identity if after == before and time.monotonic() < deadline else None
    except (OSError, ValueError, AttributeError):
        return None


def process_session_matches(identity, session):
    """An explicit process session must equal this transcript, never a nearby one."""
    identity = _mapping(identity)
    explicit = False
    if identity.get("session_id") is not None:
        if identity["session_id"] != session.get("session_id"):
            return False
        explicit = True
    if identity.get("session_path") is not None:
        if identity["session_path"] != session.get("session_path"):
            return False
        explicit = True
    paths = identity.get("fd_paths") or []
    if paths and (len(paths) != 1 or paths[0] != session.get("session_path")):
        return False  # Observed FD conflict is never overridden by argv or task text.
    return explicit or bool(identity.get("fd_complete") and len(paths) == 1)


def correlate_subagent_activity(agents, job, sessions, *, process_evidence=None, deadline=None):
    """Bind a unique exact task to the sole live child with direct session proof.

    Timestamp proximity is only a consistency check. It cannot identify a call:
    Identity requires the PID's explicit session argument or open transcript FD,
    its complete task hash inside the first user turn, the same parent session,
    and unique call/session/process evidence.
    """
    for node in agents:
        if (node.get("jobId") == job.get("job_id")
                and _mapping(node.get("process_evidence")).get("match") == "unique_exact_task_and_job_child"):
            node.pop("process_evidence", None)
            node.update(active=False, activity=None)
            if node.get("call_pending"):
                node.update(status="unknown", state="unknown")
    if not job.get("open") or not job.get("session"):
        return
    nested = _mapping(job.get("activity")).get("nested") or []
    if len(nested) != 1:
        return
    process = nested[0]
    proof = _mapping(_mapping(process_evidence).get(process.get("id")))
    process_start = timestamp(proof.get("started_at"))
    if proof.get("alive") is not True or proof.get("sibling_count") != 1 or process_start is None:
        return
    matches = []
    deadline = min(deadline, time.monotonic() + 0.05) if deadline is not None else time.monotonic() + 0.05
    for node in agents:
        if (node.get("kind") != "subagent" or node.get("jobId") != job.get("job_id")
                or node.get("session") != job.get("session") or node.get("call_pending") is not True):
            continue
        fingerprint = _mapping(node.get("task_fingerprint"))
        size, digest = fingerprint.get("chars"), fingerprint.get("sha256")
        call_start = timestamp(node.get("startedAt"))
        if (type(size) is not int or not 32 <= size <= 16 * 1024 or not isinstance(digest, str)
                or call_start is None or fingerprint.get("pending_matches", 1) != 1):
            continue
        for session in sessions or ():
            if not process_session_matches(proof.get("session_identity"), session):
                continue
            session_start = timestamp(session.get("started_at"))
            text = session.get("first_user_text")
            if (session_start is None or abs(process_start - session_start) > 5
                    or not -1 <= session_start - call_start <= 30 or not isinstance(text, str)
                    or not 0 <= len(text) - size <= 1024):
                continue
            for offset in range(len(text) - size + 1):
                if time.monotonic() >= deadline:
                    return  # Uniqueness was not established within the matching budget.
                if hashlib.sha256(text[offset:offset + size].encode("utf-8")).hexdigest() == digest:
                    matches.append((node, session))
                    break
    if len(matches) != 1:
        return
    node, session = matches[0]
    node.update(active=True, status="running", state="working",
                activity={key: process.get(key) for key in ("state", "detail", "since_ts", "last_progress_ts", "nested")},
                process_evidence={"pid": proof.get("pid"), "started_at": proof["started_at"],
                                  "job_id": job["job_id"], "session_id": session["session_id"],
                                  "match": "unique_exact_task_and_job_child"})


# Internals.

def _job_projection(record, sources, epoch, missing):
    """Project the raw job document, falling back to the assembled pi_jobs record."""
    job_id = label(record.get("job_id"))
    if job_id and sources.job_document is not None:
        document, error = _call(sources.job_document, job_id, default=None, error=True)
        if error and not any(item.startswith("job.json") for item in missing):
            missing.append("job.json documents are not readable")
        elif isinstance(document, dict):
            return job_facts(document, epoch, job_id)
    watchdog = record.get("watchdog") if isinstance(record.get("watchdog"), dict) else {}
    status = label(record.get("status")) or "unknown"
    updated = timestamp(record.get("updated_at"))
    return {"job_id": job_id, "profile": label(record.get("profile")), "status": status,
            "open": bool(record.get("open")) if isinstance(record.get("open"), bool)
            else status in OPEN_PI_STATUSES,
            "job_class": None, "queue_state": None, "queue_age_s": None,
            "watchdog_state": label(watchdog.get("state")),
            "watchdog_since": timestamp(watchdog.get("since_ts")), "watchdog_activity_ts": updated,
            "updated_ts": updated, "started_ts": timestamp(record.get("started_at")),
            "runner_pid": None, "pi_pid": None, "pi_start": None, "active_turn": False,
            "cwd": None, "session_file": None, "session_id": None}


def _job_progress(facts):
    """Progress evidence that only a real activity signal can move.

    ``updated_at`` is deliberately excluded: the watchdog rewrites job.json when
    it records a stall, which would otherwise look like progress.
    """
    return [value for value in (facts.get("watchdog_activity_ts"),) if value is not None]


def _job_roots(facts, tree, btime, hertz):
    """Live, verifiably-owned pids of a job; pid reuse must not adopt a stranger."""
    roots = []
    job_id = facts.get("job_id")
    runner = facts.get("runner_pid")
    if runner and runner in tree:
        cmdline = _cmdline(tree, runner)
        if JOB_RUNNER in cmdline and (job_id is None or job_id in cmdline):
            roots.append(runner)
    pi_pid = facts.get("pi_pid")
    if pi_pid and pi_pid not in roots and pi_pid in tree and _is_pi(_cmdline(tree, pi_pid)):
        detached = bool(roots) and tree[pi_pid][0] != roots[0]
        if not detached and _start_matches(tree[pi_pid][1], facts.get("pi_start"), btime, hertz):
            roots.append(pi_pid)
    return roots


def _start_matches(start_ts, jiffies, btime, hertz):
    if start_ts is None or jiffies is None or btime is None or not hertz:
        return True
    return abs((btime + jiffies / hertz) - start_ts) <= 2.0


def _streams(sources, pids):
    """Socket records plus the mode that produced them.

    ``ss`` can succeed while attributing nothing: under ``PrivateUsers=yes`` the
    kernel hides ``pid=`` of sockets owned by processes outside the service's
    user namespace.  Records without an owner cannot say *which* executor is
    streaming, so the ``/proc/net`` + fd-inode path is tried before they are
    accepted, and the mode that survived is what the caller reports.
    """
    streams, error = _call(sources.streams, default=None, error=True)
    ss = streams if not error and isinstance(streams, list) else None
    if ss is not None and any(item.get("pid") for item in ss):
        return ss[:MAX_STREAMS], "ss"
    fallback, fallback_error = _call(sources.fallback_streams, list(pids),
                                     default=None, error=True)
    if (not fallback_error and isinstance(fallback, list)
            and any(item.get("pid") for item in fallback)):
        return fallback[:MAX_STREAMS], "proc-net"
    if ss is not None:
        return ss[:MAX_STREAMS], "ss-unattributed"
    return [], "none"


def _fd_candidates(tree, limit=MAX_FD_PIDS):
    """Pids worth an fd scan for socket ownership: executors and their subtree."""
    seeds = [pid for pid in tree
             if _is_pi(_cmdline(tree, pid)) or JOB_RUNNER in _cmdline(tree, pid)]
    children = _children_of(tree)
    found, seen = [], set()
    queue = deque(sorted(seeds))
    while queue and len(found) < limit:
        pid = queue.popleft()
        if pid in seen:
            continue
        seen.add(pid)
        found.append(pid)
        queue.extend(sorted(children.get(pid, ())))
    return found


def _children_of(tree):
    children = {}
    for pid, info in (tree or {}).items():
        parent = number(info[0], maximum=2 ** 31) if isinstance(info, (tuple, list)) and info else None
        if parent is not None:
            children.setdefault(int(parent), []).append(pid)
    return children


def _scope(tree, children, roots, own_pi):
    """Split the subtree into the executor's own pids and nested pi subagent roots.

    A pi process belongs to the executor itself only when it is the first pi
    found under a Pi job root (``own_pi=ANY_PI``); every other pi starts a nested
    scope whose descendants belong to the subagent, not to these rules.
    """
    own, nested = set(), []
    queue = deque(sorted(roots))
    seen = set(roots)
    own_pi_found = any(_is_pi(_cmdline(tree, pid)) for pid in roots)
    while queue:
        pid = queue.popleft()
        own.add(pid)
        for child in sorted(children.get(pid, ())):
            if child in seen:
                continue
            child_is_pi = _is_pi(_cmdline(tree, child))
            if not child_is_pi or (own_pi == ANY_PI and not own_pi_found):
                own_pi_found = own_pi_found or child_is_pi
                seen.add(child)
                queue.append(child)
            else:
                nested.append(child)
    return own, nested


def _nested_nodes(nested, *, tree, children, streams, endpoint, vllm, child_jsonl_ages,
                  subagent_names, delegated, fresh_s, stall_s, now, depth, budget):
    """Classify nested pi subagents within the depth, child and node budgets."""
    budget = budget if isinstance(budget, dict) else {"total": 0}
    entries = []
    single_name = (next(iter(subagent_names or {}), None) if len(nested[:MAX_CHILDREN]) == 1
                   and len(subagent_names or {}) == 1 else None)
    for index, pid in enumerate(nested[:MAX_CHILDREN]):
        if depth + 1 >= MAX_DEPTH or budget["total"] >= MAX_NESTED_TOTAL:
            break
        budget["total"] += 1
        child = classify_node(
            tree=tree, root_pids=[pid], children=children, streams=streams, endpoint=endpoint,
            vllm=vllm, jsonl_ages=child_jsonl_ages, fallback_ts=(), job=None, fresh_s=fresh_s,
            stall_s=stall_s, now=now, depth=depth + 1, own_pi=NO_PI, budget=budget)
        name = single_name if index == 0 else None
        entry = _nested_entry(f"pid:{pid}", name, child)
        entries.append(entry)
    room = delegated[:max(0, MAX_CHILDREN - len(entries))]
    for record in room:
        activity = record.get("activity") if isinstance(record, dict) else None
        if isinstance(activity, dict):
            entries.append(_nested_entry(f"pi_job:{record.get('job_id')}", record.get("task"), activity))
    return entries


def _nested_entry(identifier, name, activity):
    activity = activity if isinstance(activity, dict) else activity_state("unknown", "no data")
    return {"id": identifier, "name": _detail(name), **activity}


def _external_streams(streams, own, endpoint, connect):
    """Sockets to non-endpoint, non-loopback hosts: connecting or established."""
    wanted = {"SYN-SENT"} if connect else {"ESTAB"}
    found = []
    for item in streams or ():
        if item.get("pid") not in own or item.get("state") not in wanted:
            continue
        if _at_endpoint(item, endpoint) or _is_loopback(item.get("raddr")):
            continue
        found.append(item)
    found.sort(key=lambda item: (-(number(item.get("rport")) or 0), str(item.get("raddr"))))
    return found


def _external_detail(external):
    stream = external[0]
    host, port = stream.get("raddr"), stream.get("rport")
    detail = f"{host}:{port}" if host and port else (host or "external socket")
    if stream.get("state") == "SYN-SENT":
        detail = f"connecting to {detail}"
    if len(external) > 1:
        detail = f"{detail} (+{len(external) - 1} more)"
    return detail


def _freshest(jsonl_ages, fallback_ts, now):
    values = [now - age for age in (jsonl_ages or {}).values()
              if number(age, maximum=10 ** 12) is not None]
    values += [value for value in (fallback_ts or ()) if number(value, maximum=253402300800) is not None]
    return max(values) if values else None


def _min_age(jsonl_ages):
    ages = [number(age, maximum=10 ** 12) for age in (jsonl_ages or {}).values()]
    ages = [age for age in ages if age is not None]
    return min(ages) if ages else None


def _freshest_name(jsonl_ages):
    """Name of the log that moved most recently, for details that cite evidence."""
    pairs = [(number(age, maximum=10 ** 12), name)
             for name, age in (jsonl_ages or {}).items() if isinstance(name, str)]
    pairs = [pair for pair in pairs if pair[0] is not None]
    return min(pairs)[1] if pairs else None


def _at_endpoint(stream, endpoint):
    if not endpoint or not isinstance(stream, dict):
        return False
    port = number(stream.get("rport"), maximum=65535)
    address = _ip(stream.get("raddr"))
    return port == endpoint[1] and address is not None and address == endpoint[0]


def _ip(value):
    try:
        return _canonical(ipaddress.ip_address(str(value)))
    except ValueError:
        return None


def _is_loopback(value):
    address = _ip(value)
    return address is not None and address.is_loopback


def _is_pi(cmdline):
    text = (cmdline or "").strip()
    if not text:
        return False
    argv0 = text.split(" ", 1)[0]
    return Path(argv0).name == "pi" or "pi-coding-agent" in text


def _cmdline(tree, pid):
    info = (tree or {}).get(pid) or ()
    return str(info[2]) if len(info) > 2 else ""


def _start_of(tree, pid):
    info = (tree or {}).get(pid) or ()
    return timestamp(info[1]) if len(info) > 1 else None


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _clean_text(value, limit):
    return value if isinstance(value, str) and 0 < len(value) <= limit and "\x00" not in value else None


def _detail(value):
    if not isinstance(value, str):
        return None
    text = " ".join(value.replace("\x00", " ").split())
    return text[:DETAIL_LIMIT] or None


def _jsonl_files(directory):
    """Session jsonl files of a directory, newest first."""
    try:
        files = [item for item in directory.iterdir() if item.is_file() and item.name.endswith(".jsonl")]
    except OSError:
        return []
    files.sort(key=lambda item: (_mtime(item), item.name), reverse=True)
    return files


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _session_name(path):
    """Display name of a subagent session, read from its head only."""
    try:
        head = bounded_read(path, SUBAGENT_HEAD_BYTES).decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    name = None
    for line in head.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("customType") != "active_agent":
            continue
        data = entry.get("data")
        if isinstance(data, dict) and isinstance(data.get("name"), str):
            name = data["name"][:120]
    return name


def _split_address(value):
    """Split an ss ``addr:port`` token (IPv6 bracketed) into (ip string, port)."""
    text = str(value or "")
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":")
    else:
        host, _, port = text.rpartition(":")
    number_port = number(port, maximum=65535)
    if not host or number_port is None:
        return None
    return (_ip(host) and str(_ip(host)), int(number_port))


def _split_hex_address(value, family=4):
    """Split a /proc/net/tcp{,6} ``HEX:HEX`` token into (ip string, port).

    The kernel prints IPv4 as one little-endian 32-bit word and IPv6 as four
    little-endian words, so each 4-byte group has to be reversed separately.
    An IPv4-mapped IPv6 word is reported as the IPv4 address it carries.
    """
    host, _, port = str(value or "").rpartition(":")
    if not host:
        return None
    try:
        # Both halves are hex words: the kernel prints the port in hex too.
        number_port = int(str(port), 16)
        raw = bytes.fromhex(host)
        if family == 10 and len(raw) == 16:
            address = ipaddress.IPv6Address(b"".join(
                bytes(reversed(raw[index:index + 4])) for index in range(0, 16, 4)))
        elif family == 4 and len(raw) == 4:
            address = ipaddress.IPv4Address(bytes(reversed(raw)))
        else:
            return None
    except (ValueError, TypeError):
        return None
    if not 0 <= number_port <= 65535:
        return None
    return (str(_canonical(address)), int(number_port))


def _call(function, *args, default=None, error=False):
    """Call an injected source, reporting failure as a value instead of raising."""
    if function is None:
        return (default, "unavailable") if error else default
    try:
        result = function(*args)
    except (OSError, ValueError, subprocess.SubprocessError, UnicodeError) as exc:
        return (default, exc) if error else default
    return (result, None) if error else result
