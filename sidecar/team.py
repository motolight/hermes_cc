"""Team observability: employee roster, derived agent states, Pi jobs, edges and stalls.

Everything here is read-only: profile SOUL.md/config.yaml markers, aggregate token
counters from native profile state databases, native Pi Bridge job.json files, agent
log mtimes and /proc metadata. No orchestration, no writes, no LLM calls.
"""

import json
import os
import re
import shlex
import threading
import time
from pathlib import Path

from safe_text import display_text
from telemetry import SECRET_LIKE as _SECRET, bounded_read, label, open_db, source, timestamp, utc
from topology import profile_node

try:
    import yaml
except ModuleNotFoundError:  # PyYAML is optional; reasoning simply stays unknown.
    yaml = None

EMPLOYEE_MARKER = "Ты — сотрудник IT-департамента"
LEAD_PROFILE = "default"
MAX_ROSTER = 32
MAX_SOUL_BYTES = 8 * 1024
MAX_CONFIG_BYTES = 64 * 1024
SOUL_HEAD_BYTES = 2048
REASONING_VALUES = frozenset({"minimal", "low", "medium", "high", "xhigh"})
PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
EMPLOYEE_NAME = PROFILE_NAME
SNAPSHOT_FILTER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

OPEN_PI_STATUSES = frozenset({"queued", "starting", "waking", "waiting_for_turn", "running", "cancelling"})
NODE_ACTIVE_STATES = frozenset({"active", "running", "working", "generating", "tool", "in_progress",
                                "queued", "streaming", "waiting", "waiting_confirmation",
                                "requires_retry", "retrying", "starting"})
NODE_IDLE_STATES = frozenset({"completed", "failed", "cancelled", "interrupted", "ended", "done",
                              "idle", "ready", "archived", "unknown"})
OPEN_CARD_STATUSES = frozenset({"triage", "todo", "scheduled", "ready", "running", "blocked", "review"})

JOB_FILE_LIMIT = 512 * 1024
MAX_JOB_DIRS = 800
MAX_ARTIFACTS_PER_JOB = 6
MAX_TASK_ARTIFACTS = 8
ARTIFACT_MAX_CHARS = 200
MAX_EDGES = 200
# v3 graph shape: one version stamp, one parent chain, one kind per relation.
SNAPSHOT_VERSION = 3
EDGE_KINDS = frozenset({"task", "message", "delegate", "wake"})
# edges[].type keeps the v2 vocabulary for consumers that have not moved to "kind".
# One v3 kind can cover two v2 names -- a card transfer was "delegate" for the one who
# delegated it and "handoff" for a third party who bound it -- so a relation that had
# its own v2 name states it at the site, and this table is only the default.
# A wake has no mirror: v2's "pi_job" always ran from a person to a job, and drawing a
# job back to the person it woke under that same name would tell a consumer that reads
# the type to find a job's owner that the job owns a person.  null says "new relation".
LEGACY_EDGE_TYPES = {"task": "handoff", "message": "dm", "delegate": "pi_job", "wake": None}
# The kinds the team layer mirrors into the agent graph out of ``pi_jobs[]`` and observed
# Open Agents calls.  They are records of the team source rather than of a profile store,
# so the byte budget bills their loss to the team source, and they come last in agents[]
# because the newest-first order there belongs to the records the sources returned.
MIRROR_NODE_KINDS = frozenset({"pi_job", "subagent"})
EDGE_DETAIL_LIMIT = 200
# A comment counts as live traffic only inside this window; older ones stay as history.
MESSAGE_ACTIVE_WINDOW_S = 45
MAX_SUBAGENTS_PER_JOB = 10
MAX_SUBAGENT_NODES = 60
SUBAGENT_TASK_LIMIT = 240
# A parent chain this long is a cycle or a corrupt id, not a real tree.
MAX_PARENT_CHAIN = 16
MENTION = re.compile(r"(?<![\w:])@([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
MAX_STALLS = 40
MAX_PI_JOBS_DEFAULT = 48
MAX_EMPLOYEE_JOBS = 8
MAX_OPEN_CARDS = 12
TEAM_DB_BUDGET_SECONDS = 1.5
CMDLINE_LIMIT = 200
KANBAN_REF = re.compile(r"\[kanban:([A-Za-z0-9._-]{1,64})/([A-Za-z0-9._-]{1,96})\]")
# ``[bind <verb> <job id> ...]``: the marker a profile writes when it hands a card to
# Pi.  Only the token in the job-id position counts, so prose that merely mentions a
# job id inside a comment about another job never attributes that job.
BIND_REF = re.compile(r"^\[bind\s+\S+\s+([A-Za-z0-9][A-Za-z0-9._:-]{7,})(?=\s|\])")
DELEGATION_BIND = re.compile(r"^\[bind\s+(?:делегирован|delegate(?:d)?)\s+", re.IGNORECASE)
COMMENT_ROUTE = re.compile(r"^@([A-Za-z0-9][A-Za-z0-9._-]{0,63})[ \t]*(?:→|->)[ \t]*"
                           r"@([A-Za-z0-9][A-Za-z0-9._-]{0,63})(?=$|[\s:;,!?])")
COMMENT_ROUTE_ARROW = re.compile(r"(?:→|->)[ \t]*@")
ROUTED_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,79}\Z")
PATH_CANDIDATE = re.compile(r"/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+")

_roster_lock = threading.Lock()
_roster_cache = (0.0, "", ())


def discover_roster(hermes_home, limit=MAX_ROSTER):
    """Lead profile plus every profile whose SOUL.md carries the department marker."""
    home = Path(hermes_home)
    roster = [{"name": LEAD_PROFILE, "lead": True, "role": "Lead (Hermes)",
               "reasoning": _reasoning_effort(home / "config.yaml")}]
    profiles = home / "profiles"
    try:
        names = sorted(entry.name for entry in os.scandir(profiles) if entry.is_dir())
    except OSError:
        names = []
    for name in names:
        if len(roster) >= limit:
            break
        if not PROFILE_NAME.fullmatch(name) or name == LEAD_PROFILE:
            continue
        role = _employee_role(profiles / name / "SOUL.md")
        if role is None:
            continue
        roster.append({"name": name, "lead": False, "role": role,
                       "reasoning": _reasoning_effort(profiles / name / "config.yaml")})
    return roster


def cached_roster(hermes_home, ttl=30.0):
    global _roster_cache
    key = str(hermes_home)
    now = time.monotonic()
    with _roster_lock:
        expires, cached_key, cached = _roster_cache
        if cached and key == cached_key and now < expires:
            return list(cached)
    roster = discover_roster(hermes_home)
    with _roster_lock:
        _roster_cache = (now + ttl, key, tuple(roster))
    return roster


def _employee_role(path):
    try:
        text = bounded_read(path, MAX_SOUL_BYTES).decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    if EMPLOYEE_MARKER not in text[:SOUL_HEAD_BYTES]:
        return None
    first = text.split("\n", 1)[0].lstrip("#").strip()
    return first[:120] or "Employee"


def _reasoning_effort(path):
    if yaml is None:
        return None
    try:
        data = yaml.safe_load(bounded_read(path, MAX_CONFIG_BYTES))
    except (OSError, ValueError):
        return None
    except Exception:
        return None  # yaml.YAMLError and parser internals
    if not isinstance(data, dict):
        return None
    agent = data.get("agent")
    if not isinstance(agent, dict):
        return None
    value = label(agent.get("reasoning_effort"))
    return value if value in REASONING_VALUES else None


def profile_state_db(hermes_home, profile):
    home = Path(hermes_home)
    return home / "state.db" if profile == LEAD_PROFILE else home / "profiles" / profile / "state.db"


def profile_log(hermes_home, profile):
    home = Path(hermes_home)
    return home / "logs" / "agent.log" if profile == LEAD_PROFILE else home / "profiles" / profile / "logs" / "agent.log"


def profile_tokens(hermes_home, profile, deadline):
    """Aggregate session token counters. Only counters leave the database."""
    path = profile_state_db(hermes_home, profile)
    if not path.is_file():
        return None
    try:
        with open_db(path, deadline) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
            if not {"id", "input_tokens", "output_tokens"} <= columns:
                return None
            latest = "MAX(COALESCE(last_activity_at, started_at))" \
                if {"last_activity_at", "started_at"} <= columns else "NULL"
            row = db.execute("SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0),"
                             f" {latest} FROM sessions WHERE COALESCE(hidden, 0) = 0").fetchone()
    except Exception:
        return None  # OSError, ValueError, sqlite3.Error: counters are simply unavailable
    if row is None:
        return None
    values = {"in": row[0], "out": row[1]}
    values["total"] = (values["in"] or 0) + (values["out"] or 0)
    values["updated_ts"] = utc(row[2])
    return values


def agent_log_age(hermes_home, profile, now):
    try:
        return max(0.0, now - profile_log(hermes_home, profile).stat().st_mtime)
    except OSError:
        return None


def derive_state(*, has_active_session=False, log_age_s=None, stall_s=900, has_open_pi_job=False,
                 has_blocked_card=False, has_running_card=False):
    """idle|working|waiting_pi|blocked|stalled|unknown per the observability contract."""
    if has_active_session:
        return "working"
    if has_open_pi_job:
        return "waiting_pi"
    # A completion or shutdown also writes agent.log. Its recent mtime proves
    # past progress, not an open turn; only ongoing assigned work corroborates it.
    if has_running_card and log_age_s is not None and log_age_s <= stall_s:
        return "working"
    if has_blocked_card:
        return "blocked"
    if has_running_card:
        return "stalled"
    if log_age_s is None:
        return "unknown"
    return "idle"


def node_state(node):
    status = node.get("status")
    if status == "stalled" or node.get("active") is True or status in NODE_ACTIVE_STATES:
        return "working" if status != "stalled" else "stalled"
    if status in NODE_IDLE_STATES:
        return "idle" if status != "unknown" else "unknown"
    return "unknown"


def active_hermes_executor(node):
    """Honor verified Hermes sessions/workers in both raw and classified shapes."""
    if node.get("kind") == "hermes":
        return node.get("active") is not False and node_state(node) == "working"
    return (node.get("kind") in {"executor", "session", "worker", "delegation"}
            and node.get("active") is True and node.get("source") != "pi"
            and node.get("role") != "Pi Bridge" and not node.get("jobId")
            and node_state(node) == "working")


def extract_artifacts(text):
    if not isinstance(text, str):
        return []
    found, seen = [], set()
    for match in PATH_CANDIDATE.findall(text):
        path = match.rstrip(".,:;!?)]}>`\"'")
        if path.count("/") < 2 or len(path) > ARTIFACT_MAX_CHARS or path in seen:
            continue
        seen.add(path)
        found.append(path)
        if len(found) >= MAX_ARTIFACTS_PER_JOB:
            break
    return found


def _epoch(value):
    return timestamp(value)


def _span(start, end):
    if start is None or end is None:
        return None
    return max(0.0, round(end - start, 1))


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _routed(value):
    if isinstance(value, str) and ROUTED_REF.fullmatch(value) and not _SECRET.search(value):
        return value
    return None


def job_timing(doc, now):
    """Separate queue admission from execution, preserving the first run boundary.

    A turn can be created while queued. Queue/runner launch timestamps identify
    execution; on rework they describe the latest round and must not overwrite an
    earlier completed round's start. Run remains the job's elapsed run window,
    not an invented sum of CPU time across turns.
    """
    queue, last_run = _mapping(doc.get("queue")), _mapping(doc.get("last_run"))
    turns = [turn for turn in (doc.get("turns") if isinstance(doc.get("turns"), list) else [])
             if isinstance(turn, dict)]
    created = _epoch(doc.get("created_at"))
    queued_at, queue_started = _epoch(queue.get("queued_at")), _epoch(queue.get("started_at"))
    status = label(doc.get("status")) or "unknown"
    open_job = status in OPEN_PI_STATUSES
    queued = status == "queued" or (open_job and queue.get("state") in {"queued", "waiting"})
    first = turns[0] if turns else {}
    first_end = _epoch(first.get("finished_at"))
    if first_end is None and len(turns) > 1:
        first_end = _epoch(turns[1].get("started_at"))
    if first_end is None and len(turns) <= 1:
        first_end = _epoch(doc.get("finished_at"))

    def in_first_run(value):
        return value is not None and (created is None or value >= created) and (first_end is None or value <= first_end)

    initial_queue = queued_at is not None and (first_end is None or queued_at <= first_end)
    explicit_start = _epoch(doc.get("started_at"))
    if not in_first_run(explicit_start) or (initial_queue and explicit_start <= queued_at):
        explicit_start = None
    launches = [value for value in (explicit_start, queue_started, _epoch(last_run.get("started_at")))
                if in_first_run(value)]
    if queued and first_end is None:
        started = None
    elif launches:
        started = launches[0]
    else:
        started = None
        if not initial_queue:
            candidate = _epoch(first.get("started_at"))
            started = candidate if in_first_run(candidate) else None
    finished = _epoch(doc.get("finished_at"))
    if finished is None and turns:
        finished = _epoch(turns[-1].get("finished_at"))
    run_end = finished
    if queued:
        # A requeued job may have earlier work, but queue time is not new execution.
        run_end = next((_epoch(turn.get("finished_at")) for turn in reversed(turns)
                        if _epoch(turn.get("finished_at")) is not None), None)
    elif run_end is None:
        run_end = now if open_job else _epoch(doc.get("updated_at"))
    queue_end = now if queued else queue_started
    if queue_end is None and queued_at is not None:
        current_launch = _epoch(last_run.get("started_at"))
        if current_launch is not None and current_launch >= queued_at:
            queue_end = current_launch

    def span(start, end):
        return _span(start, end) if start is not None and end is not None and end >= start else None

    return {"created": created, "started": started, "finished": finished,
            "durations": {"queue": span(queued_at, queue_end),
                          "wait": span(created, started if started is not None else now if queued else None),
                          "run": span(started, run_end)}}


def parse_job(name, doc, now):
    """Project one raw job.json onto the compact pi_jobs[] contract."""
    origin, queue = _mapping(doc.get("origin")), _mapping(doc.get("queue"))
    wake, delivery = _mapping(doc.get("wake")), _mapping(doc.get("delivery"))
    watchdog = _mapping(doc.get("watchdog"))
    status = label(doc.get("status")) or "unknown"
    timing = job_timing(doc, now)
    created, started, finished = (timing[key] for key in ("created", "started", "finished"))
    updated = _epoch(doc.get("updated_at"))
    open_job = status in OPEN_PI_STATUSES
    match = next((found for key in ("task", "task_preview")
                  if isinstance(doc.get(key), str) and (found := KANBAN_REF.search(doc[key]))), None)
    profile = label(origin.get("profile"))
    if profile is not None and not PROFILE_NAME.fullmatch(profile):
        profile = None
    watchdog_since = _epoch(watchdog.get("suspected_since")) or _epoch(watchdog.get("last_activity_at"))
    return {
        "job_id": label(doc.get("job_id")) or name,
        "profile": profile,
        # Where the profile came from, so a reader can weigh it: "bridge" is what the
        # job's own record states, "kanban" and "session" are the witnesses
        # resolve_job_owners accepts, None means nothing witnessed one.
        "profile_source": "bridge" if profile else None,
        "session": _node_ref(doc.get("pi_session_id")),
        "board": match.group(1) if match else None,
        "task": match.group(2) if match else None,
        "status": status,
        "open": open_job,
        "pi_thinking": label(doc.get("pi_thinking")),
        "created_at": utc(created),
        "started_at": utc(started),
        "finished_at": utc(finished),
        "updated_at": utc(updated),
        "durations": timing["durations"],
        "wake_routed": _routed(wake.get("routed")),
        "wake_delivered": bool(wake.get("delivered")),
        "wake_at": utc(_epoch(wake.get("at")) or _epoch(delivery.get("at"))),
        "delivery_attempted": bool(delivery.get("attempted")),
        "watchdog": {"state": label(watchdog.get("state")), "since_ts": utc(watchdog_since)},
        "artifacts": extract_artifacts(doc.get("final_result") or doc.get("error") or ""),
    }


def collect_pi_jobs(bridge_home, now, limit=MAX_PI_JOBS_DEFAULT):
    """Most recent native Pi Bridge jobs, newest first, bounded reads only."""
    if bridge_home is None:
        return []
    root = Path(bridge_home) / "jobs"
    try:
        candidates = []
        with os.scandir(root) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        candidates.append((entry.stat().st_mtime, entry.name))
                except OSError:
                    continue
    except OSError:
        return []
    candidates.sort(key=lambda item: (-item[0], item[1]))
    jobs = []
    for _, name in candidates[:MAX_JOB_DIRS]:
        if len(jobs) >= max(0, limit):
            break
        try:
            doc = json.loads(bounded_read(root / name / "job.json", JOB_FILE_LIMIT))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        jobs.append(parse_job(name, doc, now))
    return jobs


NODE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,120}\Z")


def _node_ref(value):
    if isinstance(value, str) and NODE_REF.fullmatch(value) and not _SECRET.search(value):
        return value
    return None


def _profile_name(value):
    """A profile name the graph may name, or None."""
    return value if isinstance(value, str) and PROFILE_NAME.fullmatch(value) else None


# The id every profile node carries, and the one endpoint that is not a profile: the
# human who writes cards in the board UI.
PROFILE_REF = "profile:"
USER_REF = "user"


def _endpoint(value):
    """One edge endpoint in the vocabulary the graph itself is drawn in.

    A record keeps its reference (``card:``, ``pi_job:``), and a person becomes the id
    of the node that draws them (``profile:<name>``) rather than a bare name, so every
    endpoint of ``edges`` is either a node id in ``agents[]`` or one of the references
    a reader resolves against ``tasks[]`` and ``pi_jobs[]``.  A name too malformed to
    be a profile name, or one that looks like a secret, yields None and the edge is not
    drawn.
    """
    if not isinstance(value, str) or not NODE_REF.fullmatch(value) or _SECRET.search(value):
        return None
    if ":" not in value:
        return value if value == USER_REF else (
            f"{PROFILE_REF}{value}" if PROFILE_NAME.fullmatch(value) else None)
    prefix, _, rest = value.partition(":")
    if prefix in ("profile", "wake"):
        return value if _profile_name(rest) else None
    return value


def v2_endpoint(value):
    """Spell an endpoint the way the pre-v3 view spelled it: people were bare names."""
    if isinstance(value, str) and value.startswith(PROFILE_REF):
        return value[len(PROFILE_REF):]
    return value


def _stamp(value):
    """An event timestamp as ISO, whether the source stores epochs or strings."""
    return utc(_epoch(value))


def _profile_set(profiles):
    """Profiles the graph has a node for, from names or from agent nodes."""
    names = set()
    for entry in profiles or ():
        name = entry if isinstance(entry, str) else entry.get("profile")
        if _profile_name(name):
            names.add(name)
    return names


def _mention(body):
    """The profile a comment body addresses, if it names one."""
    match = MENTION.search(body if isinstance(body, str) else "")
    return _profile_name(match.group(1).rstrip(".,;:!?") if match else None)


def explicit_comment_recipient(body, author):
    """Return (route syntax present, proven recipient) for an author-written header.

    A header may follow one native bind line. Other prose, quotations, code blocks
    or multiple arrow routes are not evidence of this comment's recipient. Keeping
    the syntax flag prevents a rejected route falling back to its first @mention.
    """
    text = body if isinstance(body, str) else ""
    arrows = list(COMMENT_ROUTE_ARROW.finditer(text))
    if not arrows:
        return False, None
    if len(arrows) != 1 or _profile_name(author) is None:
        return True, None
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and BIND_REF.match(lines[0].strip()):
        lines.pop(0)
    while lines and not lines[0].strip():
        lines.pop(0)
    header = lines[0] if lines else ""
    # Markdown's four-space indent is a code block, not an addressing header.
    if header.startswith("\t") or len(header) - len(header.lstrip(" ")) >= 4:
        return True, None
    route = COMMENT_ROUTE.match(header.lstrip(" "))
    if not route or route[1] != author:
        return True, None
    target = _profile_name(route[2].rstrip("."))
    return True, target if target and target != author else None


def _delegator(task):
    """Who actually handed this card to its assignee: the creator, else the first
    foreign [bind author. Returns None when nobody but the assignee touched it."""
    assignee = task.get("assignee")
    creator = _profile_name(task.get("createdBy"))
    if creator and creator != assignee:
        return creator
    for comment in task.get("comments") or ():
        author = _profile_name(comment.get("author"))
        body = comment.get("body")
        if author and author != assignee and isinstance(body, str) and body.startswith("[bind"):
            return author
    return None


# A Pi session is named by its uuid; the job record names the transcript *file*, whose
# stem carries the same uuid in upper case.  One key for both spellings.
SESSION_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _session_key(value):
    """The session a record belongs to, from either spelling, or None."""
    if not isinstance(value, str):
        return None
    found = SESSION_KEY.search(value)
    if found is not None:
        return found.group(0).lower()
    return value.strip().lower() or None


def resolve_job_owners(pi_jobs, tasks, live):
    """Say who handed a Pi job over when the bridge record itself stays silent.

    ``job.json`` names its origin profile only when the bridge was told one: a job that
    arrived from the chat UI carries no profile at all, and a job with no owner is a Pi
    job the graph cannot hang under anybody.  Two witnesses fill the gap, best first:

    ``kanban``
        the ``[bind <verb> <job id> ...]`` marker a profile wrote about that exact job,
        which is that profile's own statement that it delegated it;
    ``session``
        the profile the Pi session that ran the job belongs to, which is the launch
        evidence the Pi collector resolved from the bridge's ``origin.ui_session_id``.
        A node speaks for a job either by carrying its job id or by naming the session
        the job ran in -- the same uuid in either spelling, since a transcript path and
        a session id are two ways of writing one thing.

    A marker only ever names the job in its own job-id position, and the job has to be
    one this snapshot holds; a comment that mentions other job ids in its prose must not
    hand those jobs to whoever wrote it.  Nothing is invented: a job no witness speaks
    of keeps ``profile: null`` and stays a root, and ``profile_source`` records which
    route was taken so a reader can weigh the claim.
    """
    jobs = [job for job in pi_jobs or () if job.get("job_id")]
    if not jobs or not any(not job.get("profile") for job in jobs):
        return
    silent = {job["job_id"] for job in jobs if not job.get("profile")}
    silent_sessions = {key for key in (_session_key(job.get("session")) for job in jobs
                                       if not job.get("profile")) if key}
    marker = {}
    for task in tasks or ():
        for comment in task.get("comments") or ():
            body = comment.get("body") if isinstance(comment.get("body"), str) else ""
            found = BIND_REF.match(body)
            author = _profile_name(comment.get("author"))
            if author and _SECRET.search(author):
                author = None
            if found and DELEGATION_BIND.match(body) and author and found.group(1) in silent and found.group(1) not in marker:
                marker[found.group(1)] = author
    by_job, by_session = {}, {}
    for node in live or ():
        name = _profile_name(node.get("profile"))
        if name is None or _SECRET.search(name):
            continue
        at = _epoch(node.get("updatedAt")) or 0.0
        job_id = node.get("jobId")
        job_id = job_id.strip() if isinstance(job_id, str) and job_id.strip() else None
        key = _session_key(node.get("session"))
        # The newest node speaks: a session that was taken over later says so with the
        # newer transcript, and an older claim on the same job or session is stale.
        for slot, ident in ((by_job, job_id if job_id in silent else None),
                            (by_session, key if key is not None and key in silent_sessions else None)):
            if ident is not None and (ident not in slot or slot[ident][1] <= at):
                slot[ident] = (name, at)
    for job in jobs:
        if job.get("profile"):
            continue
        job_id = job["job_id"]
        owner = marker.get(job_id)
        route = "kanban" if owner else None
        if owner is None:
            claimed = by_job.get(job_id) or by_session.get(_session_key(job.get("session")) or "")
            owner = claimed[0] if claimed else None
            route = "session" if owner else None
        if owner:
            job["profile"] = owner
            job["profile_source"] = route


def graph_edges(tasks, pi_jobs, events=(), profiles=None, epoch=None):
    """Directed edges of the living graph: who holds a card, who wrote to whom, who
    delegated a job to Pi and which job actually woke its owner.

    Every endpoint is something the snapshot can draw: a profile as the ``profile:<name>``
    id its agent node carries, a card as ``card:<board>:<task>``, a Pi job as
    ``pi_job:<job_id>``, a wake's recipient as ``wake:<profile>``, and the human in the
    board UI as ``user``.  ``profiles`` is the set of profiles the graph has a node for
    (names or agent nodes) and limits the relations between people: an endpoint the
    roster does not know is dropped instead of inventing a node, because an edge to
    nowhere is worse than a missing one.  Left empty, nothing is limited, which is how
    a caller that has no roster reads the graph.  ``active`` means the relation is live
    now, not merely recorded: an open card, a comment from the last day, a job that can
    still be talked to, a wake that actually arrived.
    """
    known = _profile_set(profiles) if profiles else None
    moment = _epoch(epoch) if epoch is not None else time.time()
    edges, seen = [], set()

    def add(origin, target, kind, *, active, at, task_id, detail, type=None):
        origin, target = _endpoint(origin), _endpoint(target)
        if not origin or not target or origin == target:
            return
        legacy = LEGACY_EDGE_TYPES[kind] if type is None else type
        # The v2 name is part of the edge's identity, not a decoration: handing a card
        # over was both a delegation and a bind-handoff, and v2 drew both.  A mirror
        # that dropped one of them would silently remove a line old consumers counted.
        key = (origin, target, kind, legacy)
        if key in seen:
            previous = next(edge for edge in edges
                            if (edge["from"], edge["to"], edge["kind"], edge["type"]) == key)
            if (_epoch(at) or 0) > (_epoch(previous.get("at")) or 0):
                previous.update(active=bool(active), at=_stamp(at), task_id=_node_ref(task_id) if task_id else None,
                                detail=display_text(detail, EDGE_DETAIL_LIMIT, single_line=True))
            return
        if len(edges) >= MAX_EDGES:
            return
        seen.add(key)
        edges.append({"from": origin, "to": target, "kind": kind,
                      "type": legacy, "active": bool(active),
                      "at": _stamp(at), "task_id": _node_ref(task_id) if task_id else None,
                      "detail": display_text(detail, EDGE_DETAIL_LIMIT, single_line=True)})

    def drawable(name):
        """Whether this end may be named at all under the caller's roster.

        The human who writes cards in the board UI is not a profile and needs no node,
        so ``user`` is always drawable; a name the roster does not know is dropped
        rather than drawing a line to a node the response cannot show.
        """
        return name is not None and (name == USER_REF or known is None or name in known)

    for task in tasks:
        ident = task.get("id")
        if not ident:
            continue
        card, task_id = f"card:{ident}", _node_ref(ident)
        status = label(task.get("status")) or "unknown"
        assignee = _profile_name(task.get("assignee"))
        open_card = status in {"running", "in_progress"}
        when = task.get("updatedAt") or task.get("createdAt")
        # The delegation is the transfer of the card itself, and only the person who
        # actually handed it over owns the edge: an assignee who wrote the card for
        # themself delegated nothing.
        delegator = _delegator(task)
        if delegator and drawable(delegator):
            add(delegator, card, "task", type="delegate", active=open_card, at=when,
                task_id=task_id, detail=f"assignee={assignee or 'unassigned'} status={status}")
        for comment in task.get("comments") or ():
            body = comment.get("body") if isinstance(comment.get("body"), str) else ""
            author = _profile_name(comment.get("author"))
            if body.startswith("[bind") and author and author != assignee and drawable(author):
                add(author, card, "task", active=open_card,
                    at=comment.get("ts") or when, task_id=task_id,
                    detail=f"bound for={assignee or 'unassigned'}")
            # A native delegation stays a job route; a reply can explicitly address
            # a colleague after its bind-result header, without another event.
            routed, recipient = explicit_comment_recipient(body, author)
            target = (None if DELEGATION_BIND.match(body.strip()) else recipient if routed else
                      None if body.lstrip().lower().startswith("[bind") else _mention(body))
            if target is None or not drawable(author) or not drawable(target):
                continue
            at = _epoch(comment.get("ts"))
            add(author, target, "message",
                active=at is not None and 0 <= moment - at <= MESSAGE_ACTIVE_WINDOW_S,
                at=comment.get("ts"), task_id=task_id, detail=body)
    for job in pi_jobs:
        job_id = job.get("job_id")
        if not job_id:
            continue
        node = f"pi_job:{job_id}"
        profile = _profile_name(job.get("profile"))
        open_job = bool(job.get("open"))
        card = f"{job['board']}:{job['task']}" if job.get("board") and job.get("task") else None
        if drawable(profile):
            add(profile, node, "delegate", active=open_job,
                at=job.get("created_at") or job.get("started_at"), task_id=card,
                detail=f"status={job.get('status') or 'unknown'}")
            # A job that never reached its owner woke nobody: the edge says the message
            # arrived, so one the gateway only took over -- or that was merely attempted
            # -- is drawn as a past relation, not as a live one.
            arrival = ("delivered" if job.get("wake_delivered") else
                       "routed" if job.get("wake_routed") else
                       "attempted" if job.get("delivery_attempted") else None)
            if arrival:
                delivered_at = _epoch(job.get("wake_at"))
                add(node, profile, "wake", active=arrival == "delivered" and delivered_at is not None
                    and 0 <= moment - delivered_at <= MESSAGE_ACTIVE_WINDOW_S,
                    at=job.get("wake_at"), task_id=card, detail=arrival)
    for event in events or ():
        if event.get("kind") != "message_agent":
            continue
        origin = _profile_name(event.get("profile") or event.get("from"))
        target = _profile_name(event.get("target") or event.get("to"))
        if not drawable(origin) or not drawable(target):
            continue
        at = _epoch(event.get("at"))
        add(origin, target, "message",
            active=at is not None and 0 <= moment - at <= MESSAGE_ACTIVE_WINDOW_S,
            at=event.get("at"), task_id=event.get("task"),
            detail=event.get("detail") or event.get("text"))
    edges.sort(key=lambda edge: edge["at"] or "", reverse=True)
    return edges[:MAX_EDGES]


def derive_edges(tasks, pi_jobs, events=()):
    """The graph in the shape v2 gave its consumers: the same edges, three fields.

    ``graph_edges`` is the only producer; this is its projection, so the pre-v3 view
    cannot drift from the view the graph is drawn from.  A relation v2 had no name for
    is not in that view: a wake runs from a job to the person it woke, and v2's only
    job-shaped name, ``pi_job``, always ran the other way.  Naming it anyway would make
    a v2 reader that looks up a job's owner by that type read the job as an owner.

    The projection also restores v2's spelling of a person, which was a bare name where
    the graph uses the node id: an old consumer that keyed on ``atlas`` keeps seeing
    exactly what it saw before.
    """
    return [{"from": v2_endpoint(edge["from"]), "to": v2_endpoint(edge["to"]),
             "type": edge["type"]}
            for edge in graph_edges(tasks, pi_jobs, events) if edge["type"] is not None]


def _names_profile(endpoint):
    """Whether an endpoint names a person, in either vocabulary, rather than a record.

    A prefixed reference other than ``profile:`` or ``wake:`` is a record (``card:``,
    ``pi_job:``, ``pi:``, ``hermes:``), and a record this response does not carry is not
    drawable.
    """
    return endpoint_profile(endpoint) is not None and not _SECRET.search(endpoint)


def live_edges(edges, nodes, cards):
    """The edges whose endpoints the response can still draw.

    Trimming a card, a job or a profile leaves a line between two things the reader no
    longer has, exactly as trimming an agent node leaves a ``links`` entry dangling --
    and ``links`` already gets dropped in that case.  A person is the one endpoint that
    does not need a node of their own here: the response lists them in ``employees``,
    and the relations that could otherwise name somebody out of thin air -- an
    @mention, a bridge-recorded job owner -- are limited to known profiles where they
    are produced.  What is left to check is that the record at the other end is in this
    body, and that a person is still named the way the graph names them.
    """
    accepted = set(nodes) | {f"card:{card}" for card in cards if card} | {USER_REF}
    return [edge for edge in edges or ()
            if edge.get("from") in accepted or _names_profile(edge.get("from") or "")
            if edge.get("to") in accepted or _names_profile(edge.get("to") or "")]


def _age(value, moment):
    """Whole seconds between an event and the snapshot moment, never negative."""
    at = _epoch(value)
    if at is None or moment is None:
        return None
    return max(0, int(moment - at))


def stamp_lifecycle(node, epoch=None):
    """How long a node has been in its state and when it last moved.

    Both answers come from the activity pass that stamped the node: ``since_ts`` is
    when the current state began, ``last_progress_ts`` the last observed evidence of
    work.  A node whose state carries no such evidence reports None for that pair, and
    an age is never counted backwards: a source clock running ahead of the snapshot
    moment reads as "just now", not as a negative duration.
    """
    activity = _mapping(node.get("activity"))
    moment = _epoch(epoch) if epoch is not None else time.time()
    for field, key in (("state_since", "since_ts"), ("last_progress_at", "last_progress_ts")):
        value = activity.get(key)
        node[field] = value if _epoch(value) is not None else None
    for field, key in (("state_duration_s", "state_since"), ("last_progress_age_s", "last_progress_at")):
        source_ts = node.get(key)
        age = _age(source_ts, moment) if source_ts else None
        node[field] = age if age is not None and age >= 0 else None


def _short_text(value, limit):
    return display_text(value, limit, single_line=True) if isinstance(value, str) else None


def pi_job_node(job, parent, epoch):
    """A compact agent node for one job in pi_jobs[]."""
    job_id = label(job.get("job_id")) or "unknown"
    profile = _profile_name(job.get("profile"))
    card = f"{job['board']}:{job['task']}" if job.get("board") and job.get("task") else None
    node = {"id": f"pi_job:{job_id}", "kind": "pi_job", "name": job_id[:80],
            "status": label(job.get("status")) or "unknown",
            "parent": parent, "depth": 2 if parent else 0, "profile": profile,
            "task": card, "session": job.get("session") if isinstance(job.get("session"), str) else None,
            # The node id is the job id with its kind in front; carrying the bare id too
            # lets a reader join this node to pi_jobs[], runs[] and the bridge directory
            # without parsing an id.
            "jobId": job_id,
            "startedAt": job.get("started_at") or job.get("created_at"),
            "updatedAt": job.get("updated_at"), "active": bool(job.get("open")),
            "activity": _mapping(job.get("activity")) or None}
    stamp_lifecycle(node, epoch)
    return node


def subagent_node(node, parent, epoch):
    """A compact agent node for one Pi subagent, copied from its transcript node."""
    ident = node.get("id") or "subagent"
    child = {"id": ident, "kind": "subagent",
             "name": (label(node.get("name")) or ident.rsplit(":", 1)[-1])[:80],
             "status": label(node.get("status")) or "unknown",
             "parent": parent,
             "depth": 3 if isinstance(parent, str) and parent.startswith("pi_job:") else 0,
             "profile": _profile_name(node.get("profile")),
             "task": _short_text(node.get("task"), SUBAGENT_TASK_LIMIT),
             "session": node.get("session") if isinstance(node.get("session"), str) else None,
             "jobId": node.get("jobId") if isinstance(node.get("jobId"), str) else None,
             "startedAt": node.get("startedAt"), "updatedAt": node.get("updatedAt"),
             "active": bool(node.get("active")), "activity": _mapping(node.get("activity")) or None}
    for key in ("observed", "call_id", "call_pending", "current_call", "task_fingerprint", "process_evidence"):
        if key in node:
            child[key] = node[key]
    stamp_lifecycle(child, epoch)
    return child


def apply_hierarchy(agents, pi_jobs, live, epoch=None):
    """Give every agent node a parent and depth, then append the pi_job and subagent nodes.

    The tree follows the facts the sources already carry, and stops where they stop:
    every profile but the lead reports the lead as its parent; a Pi job reports the
    profile recorded as its origin (resolve_job_owners); a subagent reports the job its
    own record names, and that session when the snapshot holds no job node for it.  A
    node whose source names no parent stays a root with ``parent: null``, because a
    guessed parent would draw a line that no source witnessed.

    Returns the nodes appended, so the caller can report how much of the graph the
    new layers added.
    """
    moment = _epoch(epoch) if epoch is not None else time.time()
    profiles = {node.get("profile"): node for node in agents
                if node.get("kind") == "profile" and _profile_name(node.get("profile"))}
    lead = profiles.get(LEAD_PROFILE)
    for name, node in profiles.items():
        node["parent"] = None if name == LEAD_PROFILE else (lead or {"id": None}).get("id")
        node["depth"] = 0 if name == LEAD_PROFILE else (1 if lead else 0)

    # Phase one: one node per job, hung off the profile the bridge recorded as origin.
    by_id = {node.get("id"): node for node in agents if node.get("id")}
    added = []
    for job in pi_jobs or ():
        if not job.get("job_id"):
            continue
        owner = profiles.get(_profile_name(job.get("profile")))
        node = pi_job_node(job, owner["id"] if owner else None, moment)
        by_id[node["id"]] = node
        added.append(node)

    # A live Pi session and the bridge's record of the same job are one relation seen
    # from two sources: the session hangs off the job node when both are present.  A
    # session whose job was dropped from this snapshot keeps whatever parent its id or
    # its profile gives it, rather than pointing at a node that is not drawn.
    job_of_pi = {node["id"]: f"pi_job:{node['jobId']}" for node in agents
                 if node.get("kind") == "pi" and node.get("id")
                 and f"pi_job:{node.get('jobId')}" in by_id}
    node_of_job = {job["job_id"]: f"pi_job:{job['job_id']}" for job in pi_jobs or ()
                   if job.get("job_id")}

    def ancestors(ident):
        """Ids in the graph that this id was built under, longest prefix first."""
        parts = ident.split(":")
        return [parts_prefix for cut in range(len(parts) - 1, 0, -1)
                if (parts_prefix := ":".join(parts[:cut])) in by_id]

    def parent_for(node):
        ident, kind = node.get("id"), node.get("kind")
        if not ident:
            return None
        # A node that names the job it ran under hangs off that job's node, when this
        # snapshot draws the job: the record of which job spawned a subagent is the
        # witness, and the id prefix is only a fallback for a node whose job id never
        # reached it.
        if kind in ("pi", "subagent"):
            drawn = node_of_job.get(node.get("jobId")) if node.get("jobId") else None
            if drawn and drawn in by_id:
                return drawn
        if kind == "pi" and ident in job_of_pi:
            return job_of_pi[ident]
        for prefix in ancestors(ident):
            if kind == "subagent" and job_of_pi.get(prefix):
                return job_of_pi[prefix]
            return prefix
        owner = profiles.get(_profile_name(node.get("profile")))
        return owner["id"] if owner else None

    for node in agents:
        if node.get("kind") == "profile":
            continue
        node["parent"] = parent_for(node)
        node["depth"] = 0

    # Phase two: subagents the graph does not carry yet, newest first, capped per job
    # and overall.  One whose owning job is not in this snapshot is left out: without
    # its parent the id says nothing, and a root subagent is a lie about the tree.
    per_parent, total = {}, 0
    for node in sorted(live or (), key=lambda item: str(item.get("updatedAt") or ""), reverse=True):
        ident = node.get("id")
        if node.get("kind") != "subagent" or not ident or ident in by_id:
            continue
        parent = parent_for(node)
        if not parent or not parent.startswith("pi_job:"):
            continue
        if per_parent.get(parent, 0) >= MAX_SUBAGENTS_PER_JOB or total >= MAX_SUBAGENT_NODES:
            continue
        per_parent[parent] = per_parent.get(parent, 0) + 1
        total += 1
        child = subagent_node(node, parent, moment)
        by_id[ident] = child
        added.append(child)
    agents.extend(added)

    # Depths last, once every parent is known: a node sits one level under its parent,
    # and a parent chain that never reaches a root -- which cannot happen, but a
    # snapshot must not hang on one -- stops at the cap.
    for node in agents:
        depth, current, seen = 0, node, set()
        while True:
            parent = current.get("parent")
            if not parent or parent in seen or parent not in by_id or depth >= MAX_PARENT_CHAIN:
                break
            seen.add(parent)
            current = by_id[parent]
            depth += 1
        node["depth"] = depth if node.get("parent") else 0
    return added


def settle_parents(agents):
    """Repair the tree after records were dropped from the body, and recount the depths.

    ``parent`` naming a node of ``agents[]`` is what lets a reader walk the graph without
    inventing a join, so a snapshot that lost records to the size budget must not keep a
    child pointing at a parent it no longer shows: such a node becomes the root of the
    fragment the reader actually holds.  Depth is then recounted from the repaired parent
    chain, because the depth a node reports is its distance from the root of the tree
    shown, not from the root of the tree the sources described.

    Returns a list in which a repaired node is replaced by a copy, so a snapshot the
    response was encoded from keeps its own records untouched and can be encoded again.
    """
    by_id = {node["id"]: node for node in agents if node.get("id")}
    orphaned = {ident for ident, node in by_id.items()
                if node.get("parent") is not None
                and (node["parent"] not in by_id or node["parent"] == ident)}
    parents = {ident: None if ident in orphaned else by_id[ident].get("parent")
               for ident in by_id}
    depths, revised = {}, {}

    def resolve(ident, trail):
        if ident in depths:
            return depths[ident]
        parent = parents[ident]
        depths[ident] = 0 if (not parent or parent not in by_id
                              or parent in trail) else resolve(parent, trail | {ident}) + 1
        return depths[ident]

    for ident in by_id:
        depth = resolve(ident, frozenset())
        node = by_id[ident]
        if node.get("parent") != parents[ident] or node.get("depth") != depth:
            revised[ident] = {**node, "parent": parents[ident], "depth": depth}
    return [revised.get(node.get("id"), node) if node.get("id") in by_id else node
            for node in agents]


def sync_activity(agents, pi_jobs, epoch=None, edges=None):
    """Refresh the state ages after the activity pass has stamped its evidence.

    The activity collector writes ``activity`` onto the jobs list and the profile
    nodes, not onto the graph this module appended: a pi_job node mirrors the
    activity of its job, and every node that already had activity evidence gets its
    ages recomputed against the snapshot moment.  Every node of ``agents[]`` leaves
    here with the four lifecycle fields, because the contract promises them on each
    node: one without evidence simply reports ``null`` everywhere, which is the
    difference between "nothing moved" and "nobody looked".
    """
    nodes = {node.get("id"): node for node in agents if node.get("kind") == "pi_job"}
    for job in pi_jobs or ():
        node = nodes.get(f"pi_job:{job.get('job_id')}") if job.get("job_id") else None
        if node is not None:
            node["activity"] = _mapping(job.get("activity")) or None
    for node in agents:
        if node.get("kind") == "profile" and _mapping(node.get("activity")).get("state") in {
                "generating", "executing_command"}:
            # These activity states require a live attributed process/socket; unlike
            # processing_context, they cannot be inferred from agent.log recency alone.
            node["state"] = "working"
        stamp_lifecycle(node, epoch)
    by_id = {node.get("id"): node for node in agents if node.get("kind") == "subagent"}
    for edge in edges or ():
        child = by_id.get(edge.get("to"))
        if child is not None and edge.get("kind") == "delegate":
            edge["active"] = bool(child.get("active"))


def endpoint_profile(value):
    """The profile an edge endpoint names, or None when it names none."""
    if not isinstance(value, str):
        return None
    prefix, _, rest = value.partition(":")
    if prefix in ("profile", "wake"):
        return rest if _profile_name(rest) else None
    return value if ":" not in value and _profile_name(value) else None


def derive_stalls(tasks, pi_jobs, agents, *, worker_stall_s, card_stall_s, now):
    stalls = []
    for task in tasks:
        if task.get("status") != "running":
            continue
        updated = _epoch(task.get("updatedAt"))
        if updated is None or now - updated <= card_stall_s:
            continue
        stalls.append({"kind": "card", "id": task.get("id"), "profile": task.get("assignee"),
                       "since_ts": task.get("updatedAt"),
                       "reason": f"running without card events for {int(now - updated)}s"})
    for job in pi_jobs:
        watchdog = _mapping(job.get("watchdog"))
        if job.get("open") and watchdog.get("state") == "suspected_stall":
            stalls.append({"kind": "pi_job", "id": f"pi_job:{job['job_id']}", "profile": job.get("profile"),
                           "since_ts": watchdog.get("since_ts"), "reason": "Pi watchdog suspects a stalled turn"})
    for node in agents:
        if node.get("kind") not in ("hermes", "worker"):
            continue
        if node_state(node) not in ("working", "stalled"):
            continue
        updated = _epoch(node.get("updatedAt"))
        if updated is None or now - updated <= worker_stall_s:
            continue
        stalls.append({"kind": "session" if node.get("kind") == "hermes" else "worker",
                       "id": node.get("id"), "profile": node.get("profile"),
                       "since_ts": node.get("updatedAt"),
                       "reason": f"active {node.get('kind')} without updates for {int(now - updated)}s"})
    stalls.sort(key=lambda entry: _epoch(entry.get("since_ts")) or 0.0)
    return stalls[:MAX_STALLS]


def apply_filters(snapshot, board=None, profile=None):
    """Server-side ?board=&profile= filtering with AND semantics."""
    if board is None and profile is None:
        return snapshot
    data = dict(snapshot)
    if board is not None:
        data["tasks"] = [task for task in snapshot.get("tasks") or [] if task.get("board") == board]
        # Board counters are a board-level census: a filtered snapshot keeps the
        # one entry the filter asks for, with its full totals intact.
        data["boards"] = [entry for entry in snapshot.get("boards") or [] if entry.get("slug") == board]
        data["communications"] = [event for event in snapshot.get("communications") or []
                                  if event.get("board") == board]
        data["history"] = {key: value for key, value in (snapshot.get("history") or {}).items()
                           if key.startswith(f"{board}:")}
        data["pi_jobs"] = [job for job in snapshot.get("pi_jobs") or [] if job.get("board") == board]
        jobs = {job.get("job_id") for job in data["pi_jobs"]}
        data["agents"] = [dict(node) for node in snapshot.get("agents") or []
                          if not node.get("jobId") or node.get("jobId") in jobs]
        for node in data["agents"]:
            current = node.get("current_task")
            if isinstance(current, dict) and current.get("board") != board:
                node["current_task"] = None
                if node.get("kind") == "profile":
                    node["task"] = None
        data["edges"] = [edge for edge in snapshot.get("edges") or []
                         if edge.get("task_id") and edge["task_id"].startswith(f"{board}:")]
    if profile is not None:
        agents = [node for node in data.get("agents", snapshot.get("agents") or []) if node.get("profile") == profile]
        runs = [node for node in snapshot.get("runs") or [] if node.get("profile") == profile]
        data["agents"] = agents
        data["runs"] = runs
        data["tasks"] = [task for task in data.get("tasks", snapshot.get("tasks") or [])
                         if task.get("assignee") == profile]
        data["pi_jobs"] = [job for job in data.get("pi_jobs", snapshot.get("pi_jobs") or []) if job.get("profile") == profile]
        data["stalls"] = [entry for entry in snapshot.get("stalls") or [] if entry.get("profile") == profile]
        data["usage"] = [row for row in snapshot.get("usage") or [] if row.get("profile") == profile]
        data["events"] = [event for event in snapshot.get("events") or [] if event.get("profile") == profile]
        data["communications"] = [event for event in data.get("communications", snapshot.get("communications") or [])
                                  if event.get("profile") == profile]
        data["issues"] = [issue for issue in snapshot.get("issues") or [] if issue.get("profile") == profile]
        data["piAgents"] = [node for node in snapshot.get("piAgents") or [] if node.get("profile") == profile]
        visible = {node.get("id") for node in agents} | {node.get("id") for node in runs}
        data["links"] = [link for link in snapshot.get("links") or []
                         if link.get("profile") == profile or {link.get("from"), link.get("to")} & visible]
        data["piLinks"] = [link for link in snapshot.get("piLinks") or []
                           if link.get("profile") == profile or {link.get("from"), link.get("to")} & visible]
        # A profile's view keeps every edge it is an end of.  An endpoint named by a
        # node id belongs to the profile that node reports, so a job or subagent edge
        # survives with its owner; an endpoint the graph has no node for is left out.
        owner = {node.get("id"): _profile_name(node.get("profile")) for node in [*agents, *runs]}
        owner.update({f"pi_job:{job['job_id']}": _profile_name(job.get("profile"))
                      for job in data["pi_jobs"] if job.get("job_id")})

        def belongs(value):
            name = endpoint_profile(value)
            return name == profile if name else owner.get(value) == profile

        data["edges"] = [edge for edge in data.get("edges", snapshot.get("edges") or [])
                         if belongs(edge.get("from")) or belongs(edge.get("to"))]
        # History is keyed by card, so it narrows with the cards the filter keeps.
        cards = {task.get("id") for task in data.get("tasks", snapshot.get("tasks") or [])}
        data["history"] = {key: value for key, value in
                           (data.get("history") or snapshot.get("history") or {}).items() if key in cards}
    visible = {node.get("id") for node in data.get("agents", snapshot.get("agents") or [])}
    cards = {task.get("id") for task in data.get("tasks", snapshot.get("tasks") or [])}
    data["edges"] = live_edges(data.get("edges", snapshot.get("edges") or []), visible, cards)
    data["agents"] = settle_parents(data.get("agents", snapshot.get("agents") or []))
    return data


def employee_processes(hermes_home, profile):
    """Live processes whose HERMES_HOME points at this profile (worker families)."""
    home = Path(hermes_home)
    expected = str(home) if profile == LEAD_PROFILE else str(home / "profiles" / profile)
    matched = {}
    btime, hertz = _boot_time()
    try:
        entries = list(os.scandir("/proc"))
    except OSError:
        return matched
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            environ = (Path("/proc") / entry.name / "environ").read_bytes()
        except OSError:
            continue
        marker = ("HERMES_HOME=" + expected).encode("utf-8", "surrogateescape")
        if not any(chunk == marker for chunk in environ.split(b"\0")):
            continue
        try:
            raw = (Path("/proc") / entry.name / "cmdline").read_bytes()
        except OSError:
            raw = b""
        cmdline = raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()[:CMDLINE_LIMIT]
        matched[pid] = _proc_parent_start(pid, btime, hertz) + (cmdline,)
    return matched


def _boot_time():
    try:
        with open("/proc/stat", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("btime "):
                    return float(line.split()[1]), os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        pass
    try:
        return None, os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError):
        return None, 100


def _proc_parent_start(pid, btime, hertz):
    try:
        text = Path("/proc", str(pid), "stat").read_text(encoding="utf-8", errors="replace")
        fields = text[text.rindex(")") + 1:].split()
        ppid = int(fields[1])
        start = float(fields[19]) / float(hertz)
        return ppid, (btime + start) if btime is not None else None
    except (OSError, ValueError, IndexError):
        return 0, None


def choose_worker_process(matched):
    if not matched:
        return None
    pids = set(matched)
    children = {pid: info for pid, info in matched.items() if info[0] in pids}
    pool = children or matched
    pid = max(pool, key=lambda key: (pool[key][1] if pool[key][1] is not None else 0.0, key))
    ppid, start, cmdline = matched[pid]
    return {"pid": pid, "cmdline": cmdline or None, "step_started_ts": utc(start)}


ACTIVITY_DETAIL_LIMIT = 200


def employee_activity(node, jobs):
    """This employee's activity, read from the snapshot the response is built on.

    ``activity.py`` stamps ``activity`` on every profile node and every Pi job, so
    this endpoint must not re-derive anything.  A Hermes profile is normally a
    thread of the shared gateway process, so its node often carries no process
    evidence of its own; the honest answer then is the aggregate of the open Pi
    jobs that profile owns, with each job's own state kept in ``nested`` so the UI
    can still draw the tree.  Where neither the node nor any job has activity, the
    answer is absence rather than a hand-written ``unknown``.
    """
    activity = node.get("activity") if isinstance(node, dict) else None
    children = []
    for job in jobs or ():
        entry = job.get("activity") if isinstance(job, dict) else None
        if isinstance(entry, dict) and entry.get("state"):
            children.append({"id": f"pi_job:{job.get('job_id')}", "name": job.get("task"), **entry})
    informative = [item for item in children if item["state"] != "unknown"]
    # The node's own answer wins, with one exception: "unknown" on the profile must
    # not hide a job this profile owns that does know what it is doing.
    if isinstance(activity, dict) and activity.get("state") and (
            activity["state"] != "unknown" or not informative):
        return activity
    if not children:
        return None
    chosen = max(informative or children,
                 key=lambda item: (_epoch(item.get("last_progress_ts")) or 0.0,
                                   _epoch(item.get("since_ts")) or 0.0, item["id"]))
    counts = {}
    for item in children:
        counts[item["state"]] = counts.get(item["state"], 0) + 1
    detail = f"{len(children)} open Pi job(s): " + ", ".join(f"{state} {count}"
                                                            for state, count in counts.items())
    latest = max(children, key=lambda item: _epoch(item.get("last_progress_ts")) or 0.0)
    return {"state": chosen["state"], "detail": detail[:ACTIVITY_DETAIL_LIMIT],
            "since_ts": chosen.get("since_ts"), "last_progress_ts": latest.get("last_progress_ts"),
            "nested": children}


def employee_detail(config, name, data, processes=None, now=None):
    """Assemble the /employee/<name> payload from the cached snapshot plus live reads."""
    now = time.time() if now is None else now
    if name not in (data.get("employees") or []):
        return None
    node = next((entry for entry in data.get("agents") or []
                 if entry.get("kind") == "profile" and entry.get("profile") == name), None) or {}
    cards = [{"id": task.get("id"), "board": task.get("board"), "title": task.get("title"),
              "status": task.get("status")}
             for task in data.get("tasks") or []
             if task.get("assignee") == name and task.get("status") in OPEN_CARD_STATUSES]
    jobs = [job for job in data.get("pi_jobs") or [] if job.get("profile") == name and job.get("open")]
    current = current_task(name, data.get("tasks") or [], jobs)
    matched = employee_processes(config.hermes_home, name) if processes is None else processes
    worker = choose_worker_process(matched)
    command = command_source = step_started_ts = None
    if worker is not None and worker.get("cmdline"):
        command = safe_command(worker["cmdline"])
        command_source, step_started_ts = "worker", worker["step_started_ts"]
    elif jobs:
        command, command_source, step_started_ts = f"Pi: job {jobs[0]['job_id']}", "pi_job", jobs[0].get("started_at")
    step_duration_s = None
    if step_started_ts is not None:
        started = _epoch(step_started_ts)
        step_duration_s = round(max(0.0, now - started), 1) if started is not None else None
    log_age = agent_log_age(config.hermes_home, name, now)
    last_progress_ts = utc(now - log_age) if log_age is not None else node.get("updatedAt")
    activity = employee_activity(node, jobs)
    if isinstance(activity, dict) and activity.get("state") == "executing_command":
        activity = {**activity, "detail": safe_command(activity.get("detail"))}
    if isinstance(activity, dict) and activity.get("last_progress_ts"):
        last_progress_ts = activity["last_progress_ts"]
    return {
        "name": name,
        "lead": name == LEAD_PROFILE,
        "state": node.get("state"),
        "reasoning": node.get("reasoning"),
        "tokens": node.get("tokens"),
        "task": current,
        "command": command,
        "command_source": command_source,
        "step_started_ts": step_started_ts,
        "step_duration_s": step_duration_s,
        "last_progress_ts": last_progress_ts,
        "activity": activity,
        "open_cards": cards[:MAX_OPEN_CARDS],
        "pi_jobs": [{"job_id": job.get("job_id"), "status": job.get("status"), "board": job.get("board"),
                     "task": job.get("task"), "pi_thinking": job.get("pi_thinking"),
                     "activity": job.get("activity")} for job in jobs[:MAX_EMPLOYEE_JOBS]],
    }


def safe_command(value):
    """Display an executable and a known operation, never arbitrary command arguments."""
    if not isinstance(value, str):
        return None
    try:
        parts = shlex.split(value)
    except ValueError:
        return None
    if not parts:
        return None
    executable = parts[0].replace("\\", "/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9._+-]{1,80}", executable) or _SECRET.search(executable):
        return None
    result = executable
    if len(parts) > 1:
        if executable in {"git", "git.exe"} and parts[1] in {"status", "diff", "log", "show", "fetch", "pull", "push", "commit", "checkout", "switch", "branch", "add"}:
            result += " " + parts[1]
        elif re.fullmatch(r"(?:python[0-9.]*|node|ruby)(?:\.exe)?", executable):
            script = parts[1].replace("\\", "/").rsplit("/", 1)[-1]
            if re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.(?:py|js|mjs|rb)", script) and not _SECRET.search(script):
                result += " " + script
    return result


def current_task(name, tasks, jobs, running=True):
    """Correlate work using explicit job/card evidence; queued assignments are not current work."""
    cards = {task.get("id"): task for task in tasks}
    for job in sorted(jobs, key=lambda item: item.get("started_at") or item.get("created_at") or "", reverse=True):
        if not job.get("open") or job.get("profile") != name or not job.get("board") or not job.get("task"):
            continue
        key = f"{job['board']}:{job['task']}"
        card = cards.get(key, {})
        return {"id": key, "board": job["board"], "title": card.get("title"),
                "status": card.get("status"), "source": "pi_job", "job_id": job.get("job_id")}
    running = [task for task in tasks if running and task.get("assignee") == name
               and task.get("status") in {"running", "in_progress"}]
    if running:
        card = max(running, key=lambda item: item.get("updatedAt") or "")
        return {key: card.get(key) for key in ("id", "board", "title", "status")} | {"source": "kanban"}
    return None


def collect_team(config, tasks, agents, runs, usage, events, epoch):
    """Build the additive team section and stamp agents, tasks and usage in place.

    ``resolve_job_owners`` runs before anything reads a job's profile, so the graph, the
    stall census, the employee views and ``pi_jobs[]`` all agree on who owns a job.
    """
    hermes_home = Path(config.hermes_home)
    roster = cached_roster(hermes_home)
    jobs_limit = getattr(config, "pi_jobs_limit", MAX_PI_JOBS_DEFAULT)
    pi_jobs = collect_pi_jobs(config.pi_bridge_home, epoch, jobs_limit)
    resolve_job_owners(pi_jobs, tasks, [*agents, *runs])

    card_states = {}
    for task in tasks:
        owner = task.get("assignee")
        if not owner:
            continue
        slot = card_states.setdefault(owner, {"blocked": False, "running": False})
        slot["blocked"] |= task.get("status") == "blocked"
        slot["running"] |= task.get("status") == "running"
    active_profiles = {node.get("profile") for node in agents
                       if active_hermes_executor(node)}
    open_by_profile = {}
    for job in pi_jobs:
        if job.get("open") and job.get("profile"):
            open_by_profile.setdefault(job["profile"], []).append(job)

    deadline = time.monotonic() + TEAM_DB_BUDGET_SECONDS
    profile_info, missing_tokens = {}, 0
    for entry in roster:
        name = entry["name"]
        tokens = profile_tokens(hermes_home, name, deadline) if time.monotonic() < deadline else None
        if tokens is None:
            missing_tokens += 1
        log_age = agent_log_age(hermes_home, name, epoch)
        slot = card_states.get(name, {"blocked": False, "running": False})
        state = derive_state(has_active_session=name in active_profiles, log_age_s=log_age,
                             stall_s=config.stall_worker_s, has_open_pi_job=bool(open_by_profile.get(name)),
                             has_blocked_card=slot["blocked"], has_running_card=slot["running"])
        profile_info[name] = {"reasoning": entry["reasoning"], "tokens": tokens, "state": state}

    for node in agents:
        info = profile_info.get(node.get("profile")) if node.get("kind") == "profile" else None
        if info is not None:
            node["state"] = info["state"]
            node["reasoning"] = info["reasoning"]
            node["tokens"] = info["tokens"]
        else:
            node["state"] = node_state(node)
    known = {node.get("profile") for node in agents if node.get("kind") == "profile"}
    for entry in roster:
        if entry["name"] not in known:
            node = profile_node(entry["name"])
            node["role"] = "Lead" if entry["lead"] else "Employee"
            node["detail"] = entry["role"] if not entry["lead"] else None
            info = profile_info.get(entry["name"], {})
            node["state"], node["reasoning"], node["tokens"] = info.get("state", "unknown"), entry["reasoning"], info.get("tokens")
            agents.append(node)

    roles = {entry["name"]: entry for entry in roster}
    for node in agents:
        if node.get("kind") == "profile" and node.get("profile") in roles:
            role = roles[node["profile"]]
            node["department_role"] = role.get("role")
            node["is_lead"] = bool(role.get("lead"))

    profile_of = {node.get("id"): node.get("profile") for node in agents}
    for node in runs:
        profile_of.setdefault(node.get("id"), node.get("profile"))
    for row in usage:
        row["profile"] = profile_of.get(row.get("agent"))

    jobs_by_card = {}
    for job in pi_jobs:
        if job.get("board") and job.get("task"):
            jobs_by_card.setdefault((job["board"], job["task"]), []).append(job)
    for task in tasks:
        short = task["id"].split(":", 1)[1] if ":" in task.get("id", "") else task.get("id")
        matched = jobs_by_card.get((task.get("board"), short), [])
        task["pi_jobs"] = [job["job_id"] for job in matched]
        artifacts = []
        for job in matched:
            for path in job.get("artifacts") or ():
                if path not in artifacts:
                    artifacts.append(path)
        task["artifacts"] = artifacts[:MAX_TASK_ARTIFACTS]

    edges = graph_edges(tasks, pi_jobs, events, agents, epoch)
    stalls = derive_stalls(tasks, pi_jobs, agents, worker_stall_s=config.stall_worker_s,
                           card_stall_s=config.stall_card_s, now=epoch)
    # Hierarchy last: it needs the finished roster, the jobs and the live nodes.
    apply_hierarchy(agents, pi_jobs, [*agents, *runs], epoch)
    for node in agents:
        if node.get("kind") == "subagent" and not node.get("jobId") and str(node.get("parent") or "").startswith("pi_job:"):
            node["jobId"] = node["parent"][len("pi_job:"):]
        jobs = pi_jobs if node.get("kind") == "profile" else [job for job in pi_jobs
                if job.get("job_id") == node.get("jobId")]
        if node.get("kind") in MIRROR_NODE_KINDS and jobs and not node.get("profile"):
            node["profile"] = jobs[0].get("profile")
        node["current_task"] = current_task(node.get("profile"), tasks, jobs, running=node.get("kind") == "profile")
        if node.get("kind") != "profile":
            binding = next((job for job in jobs if job.get("board") and job.get("task")), None)
            card = next((task for task in tasks if binding and task.get("id") == f"{binding['board']}:{binding['task']}"), {})
            node["bound_task"] = ({"id": f"{binding['board']}:{binding['task']}", "board": binding["board"],
                                   "title": card.get("title"), "status": card.get("status"), "source": "pi_job",
                                   "job_id": binding["job_id"]} if binding else None)
        if node.get("kind") == "profile":
            node.setdefault("task", (node["current_task"] or {}).get("id"))
        if node.get("kind") == "subagent" and node.get("parent") and len(edges) < MAX_EDGES:
            edges.append({"from": node["parent"], "to": node["id"], "kind": "delegate", "type": "pi_job",
                          "active": bool(node.get("active")), "at": node.get("startedAt"),
                          "task_id": (node.get("current_task") or {}).get("id"), "job_id": node.get("jobId"),
                          "detail": "subagent session"})
    # An edge is only worth drawing when the reader holds both ends of it: an agent node
    # -- which includes the job and subagent nodes the pass above just appended -- or a
    # card of this snapshot.  Endpoints come from raw sources, so a record the collector
    # or the size budget dropped can otherwise leave a line pointing at nothing.
    edges = live_edges(edges, {node["id"] for node in agents if node.get("id")},
                       {task["id"] for task in tasks if task.get("id")})

    employees = [entry["name"] for entry in roster]
    limits = []
    if missing_tokens:
        limits.append(f"Token counters unavailable for {missing_tokens} roster profile(s).")
    if len(pi_jobs) >= jobs_limit:
        limits.append(f"Only the {jobs_limit} most recent Pi jobs are included.")
    status = "available" if roster and not missing_tokens else "partial" if roster else "unavailable"
    detail = (f"Roster of {len(employees)} profiles; {len(pi_jobs)} recent Pi jobs; "
              f"{len(stalls)} stall(s) above configured thresholds.")
    return {"pi_jobs": pi_jobs, "edges": edges, "stalls": stalls, "employees": employees,
            "source": {**source("team", "HCC team observability", status, detail),
                       "missing": [] if status == "available" else ["Token counters for some profiles"],
                       "limits": limits or ["Only the newest bounded slice of each native source is read."],
                       "recommendation": None if status == "available" else "Verify readable profile state databases."}}
