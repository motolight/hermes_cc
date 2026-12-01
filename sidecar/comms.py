"""Employee communication events: card comments and Pi Bridge wake signals.

Both channels already exist on disk and are written by other components: Hermes
posts one comment per bridge callback onto the bound card, and Pi Bridge records
one wake request per job. This module reads those two evidence sources and turns
them into a chronological "who wrote to whom" tape. It never sends, spawns,
rewrites, or deletes anything, and it never reads job wake payloads.
"""

import re
import sqlite3
import time
from pathlib import Path

from kanban import board_registry
from pi_integration import MAX_JOB_BYTES, bounded_json, enumerate_jobs
from safe_text import display_text
from team import KANBAN_REF, PROFILE_NAME, BIND_REF, DELEGATION_BIND, explicit_comment_recipient
from telemetry import label, open_db, source, sqlite_columns, timestamp, utc

WINDOW_SECONDS = 7 * 86400
MAX_COMMENTS_PER_BOARD = 300
MAX_COMMENTS_TOTAL = 400
MAX_WAKE_JOBS = 80
MAX_COMMS_EVENTS = 120
COMMENT_BODY_LIMIT = 400
# Bound the text inside SQLite so an oversized comment never reaches the heap.
COMMENT_SCAN_CHARS = 2048
COMMENT_FIELDS = frozenset({"task_id", "author", "body", "created_at"})
MENTION = re.compile(r"@([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
BIND_PREFIX = re.compile(r"\A\[bind", re.IGNORECASE)
# Hermes bridge callbacks share one shape, "[bind <verb> <job> ...]"; the verb
# says what kind of communication the comment carries.
BIND_KINDS = (("делегирован", "delegation"), ("готово", "result"),
              ("возврат", "feedback"), ("wake", "wake"))
TITLES = {"message": "Comment", "delegation": "Delegated", "result": "Completed",
          "feedback": "Rework requested", "wake": "Wake signal"}
REDACTED = "[redacted]"


def comment_kind(body):
    """Classify a raw comment body into a comms kind."""
    text = body.strip() if isinstance(body, str) else ""
    if not BIND_PREFIX.match(text):
        return "message"
    head = text[len("[bind"):].lstrip().casefold()
    for prefix, kind in BIND_KINDS:
        if head.startswith(prefix):
            return kind
    return "delegation"


def comment_body(value):
    """Sanitized one-line text, or None when the body was nothing but secret material."""
    text = display_text(value, COMMENT_BODY_LIMIT, single_line=True)
    return None if text is None or text == REDACTED else text


def mention(body):
    """First profile-looking ``@mention`` in a raw body."""
    if not isinstance(body, str):
        return None
    for match in MENTION.finditer(body):
        name = label(match[1].rstrip(".,;:!?"))
        if name and PROFILE_NAME.fullmatch(name):
            return name
    return None


def comment_recipient(body, author=None):
    """Only a structured job binding or an explicit mention establishes a receiver."""
    text = body.strip() if isinstance(body, str) else ""
    found = BIND_REF.match(text)
    if found and DELEGATION_BIND.match(text):
        return f"pi_job:{found[1]}"
    routed, recipient = explicit_comment_recipient(body, author)
    if routed:
        return recipient
    if BIND_PREFIX.match(text):
        return None
    return mention(text)


def _comment_rows(db, since, limit):
    """One board's comments newer than ``since``, newest first, with a hard cap.

    Table names are module literals; only column names that the live schema
    actually declares reach the statement. Returns ``(rows, truncated)``.
    """
    columns = sqlite_columns(db, "task_comments")
    if not COMMENT_FIELDS <= columns:
        return [], False
    ident = "c.id" if "id" in columns else "c.rowid"
    assignee = "t.assignee AS assignee" if "assignee" in sqlite_columns(db, "tasks") else "NULL AS assignee"
    rows = db.execute(
        f"SELECT c.task_id AS task_id, c.author AS author, c.created_at AS created_at,"
        f" substr(c.body, 1, {COMMENT_SCAN_CHARS}) AS body, {ident} AS comment_id, {assignee}"
        " FROM task_comments c JOIN tasks t ON t.id = c.task_id"
        " WHERE c.created_at >= ? ORDER BY c.created_at DESC LIMIT ?",
        (since, limit + 1),
    ).fetchall()
    return rows[:limit], len(rows) > limit


def comment_events(rows, board):
    """Turn one board's comment rows into comms events (newest first)."""
    events = []
    for index, row in enumerate(rows):
        at = utc(timestamp(row["created_at"]))
        task_id = label(row["task_id"])
        if at is None or task_id is None:
            continue
        raw = row["body"]
        kind = comment_kind(raw)
        author = label(row["author"])
        reference = f"{board}:{task_id}"
        comment_id = row["comment_id"]
        ident = comment_id if type(comment_id) is int and comment_id > 0 else f"x{index}"
        events.append({
            "id": f"{reference}:c{ident}",
            "channel": "communication",
            "kind": kind,
            "at": at,
            "from": author,
            "to": comment_recipient(raw, author),
            "body": comment_body(raw),
            "title": TITLES[kind],
            "thread": reference,
            "task": reference,
            "board": board,
            "profile": author,
            "source": "kanban",
        })
    return events


def _card_reference(job):
    """The ``<board>:<task>`` a Pi job mentions in its task text, if any."""
    for key in ("task", "task_preview"):
        value = job.get(key)
        if not isinstance(value, str):
            continue
        match = KANBAN_REF.search(value[:COMMENT_SCAN_CHARS])
        board, task = (label(match[1]), label(match[2])) if match else (None, None)
        if board and task:
            return board, task
    return None, None


def wake_event(job, key):
    """One bridge job record as a wake event, or None when it carries no wake."""
    if not isinstance(job, dict):
        return None
    wake = job.get("wake")
    wake = wake if isinstance(wake, dict) else {}
    if not (wake.get("routed") or wake.get("delivered")):
        return None
    origin = job.get("origin")
    origin = origin if isinstance(origin, dict) else {}
    delivery = job.get("delivery")
    delivery = delivery if isinstance(delivery, dict) else {}
    profile = label(origin.get("profile"))
    job_id = label(job.get("job_id")) or key
    at = timestamp(delivery.get("at")) or timestamp(job.get("finished_at")) or timestamp(job.get("updated_at"))
    at = utc(at)
    if at is None:
        return None
    status = label(job.get("status")) or "unknown"
    board, task = _card_reference(job)
    return {
        "id": f"wake:{job_id}",
        "channel": "communication",
        "kind": "wake",
        "at": at,
        "from": "pi",
        "to": profile,
        "body": f"Pi job {job_id} wake {profile or 'unknown'} ({status})",
        "title": "Bridge wake",
        "thread": f"{board}:{task}" if board and task else None,
        "task": f"{board}:{task}" if board and task else None,
        "board": board,
        "profile": profile,
        "source": "pi-bridge",
    }


def collect_comms(home, bridge_jobs_dir, now_epoch, deadline):
    """Collect the communication tape: card comments plus bridge wake signals.

    Returns ``(events, source)`` with at most ``MAX_COMMS_EVENTS`` events, newest
    first. ``bridge_jobs_dir`` may be None, which leaves the kanban channel alone.
    """
    home = Path(home)
    events, limited, boards_read, wakes = [], False, 0, 0
    remaining = MAX_COMMENTS_TOTAL
    entries, registry_limited = board_registry(home, deadline)
    limited |= registry_limited
    for slug, path, archived, _name in entries:
        if archived:
            continue
        if remaining <= 0 or time.monotonic() >= deadline:
            limited = True
            break
        try:
            with open_db(path, deadline) as db:
                db.text_factory = lambda data: data.decode("utf-8", errors="replace")
                rows, truncated = _comment_rows(db, now_epoch - WINDOW_SECONDS,
                                                min(remaining, MAX_COMMENTS_PER_BOARD))
        except FileNotFoundError:
            # The registry always lists the default board, whether or not that
            # database exists. A named board losing its file mid-walk is a gap.
            limited |= slug != "default"
            continue
        except (OSError, ValueError, sqlite3.Error):
            limited = True
            continue
        boards_read += 1
        remaining -= len(rows)
        limited |= truncated
        events.extend(comment_events(rows, slug))

    if bridge_jobs_dir is not None:
        keys, notes = [], set()
        try:
            keys = enumerate_jobs(Path(bridge_jobs_dir), notes, deadline)
        except (OSError, ValueError):
            limited = True
        limited |= len(keys) > MAX_WAKE_JOBS or bool(notes)
        for key in keys[:MAX_WAKE_JOBS]:
            if time.monotonic() >= deadline:
                limited = True
                break
            try:
                job = bounded_json(Path(bridge_jobs_dir), (key, "job.json"), MAX_JOB_BYTES)
            except (OSError, ValueError):
                limited = True
                continue
            event = wake_event(job, key)
            if event is not None:
                wakes += 1
                events.append(event)

    events.sort(key=lambda event: event["at"] or "", reverse=True)
    limited |= len(events) > MAX_COMMS_EVENTS
    events = events[:MAX_COMMS_EVENTS]
    comments = sum(1 for event in events if event["source"] == "kanban")
    if not boards_read and not wakes:
        info = source("comms", "Employee communications", "unavailable",
                      "No card comments or bridge wake signals could be read.")
    else:
        info = source("comms", "Employee communications",
                      "partial" if limited else "available",
                      f"Read {comments} card comment(s) from {boards_read} board(s) and {wakes} bridge wake signal(s).")
        if limited:
            info["detail"] += " Some events are unavailable or exceed collection limits."
    info["limits"] = [
        f"Only comments from the last {WINDOW_SECONDS // 86400} day(s) are collected.",
        f"At most {MAX_COMMENTS_TOTAL} comments ({MAX_COMMENTS_PER_BOARD} per board) and "
        f"{MAX_WAKE_JOBS} job directories are read; the tape keeps the newest {MAX_COMMS_EVENTS} events.",
    ]
    return events, info


def team_communications(events, jobs, nodes, now):
    """Use the resolved job owners and witnessed subagent sessions for the same tape."""
    merged = {event["id"]: dict(event) for event in events}
    by_job = {job["job_id"]: job for job in jobs}

    def add(ident, kind, at, origin, target, job, body, active=False):
        epoch = timestamp(at)
        if epoch is None or now - epoch > WINDOW_SECONDS:
            return
        card = f"{job['board']}:{job['task']}" if job.get("board") and job.get("task") else None
        merged[ident] = {"id": ident, "channel": "communication", "kind": kind, "at": utc(epoch),
            "from": origin, "to": target, "from_id": origin, "to_id": target,
            "job_id": job["job_id"], "body": comment_body(body), "title": TITLES.get(kind, kind),
            "thread": card, "task": card, "board": job.get("board"), "profile": job.get("profile"),
            "source": "pi-bridge" if not ident.startswith("subagent:") else "pi-session",
            "active": bool(active)}

    for job in jobs:
        ident, profile = job["job_id"], job.get("profile")
        origin = f"profile:{profile}" if profile else None
        target = f"pi_job:{ident}"
        add(f"delegate:{ident}", "delegation", job.get("created_at"), origin, target, job,
            f"Pi job {ident} delegated", job.get("open"))
        if job.get("finished_at"):
            add(f"result:{ident}", "result", job["finished_at"], target, None, job,
                f"Pi job {ident}: {job.get('status') or 'unknown'}")
        wake = merged.get(f"wake:{ident}")
        if wake:
            delivered_at = timestamp(job.get("wake_at"))
            wake.update(from_id=target, to_id=origin, job_id=ident, profile=profile,
                        active=bool(job.get("wake_delivered") and delivered_at is not None
                                    and 0 <= now - delivered_at <= 45),
                        arrival="delivered" if job.get("wake_delivered") else "routed")
    for event in merged.values():
        if event.get("source") == "kanban":
            at = timestamp(event.get("at"))
            event["active"] = at is not None and 0 <= now - at <= 45
    for node in nodes:
        job = by_job.get(node.get("jobId"))
        if node.get("kind") == "subagent" and job and node.get("parent"):
            add(f"{node['id']}:started", "delegation", node.get("startedAt"),
                node["parent"], node["id"], job, f"Subagent {node.get('name') or node['id']} started",
                node.get("active"))
    return sorted(merged.values(), key=lambda event: event.get("at") or "", reverse=True)[:MAX_COMMS_EVENTS]


def correlate_pi_events(events, jobs):
    """Keep the rich native event body, sharing identity and resolved endpoints with the tape."""
    by_job = {job["job_id"]: job for job in jobs}
    for event in events:
        job = by_job.get(event.get("job_id"))
        if job is None:
            continue
        profile = f"profile:{job['profile']}" if job.get("profile") else None
        target = f"pi_job:{job['job_id']}"
        kind = event.get("kind")
        if event.get("executor_kind") == "subagent":
            child = event.get("executor_id")
            if kind == "delegation":
                event.update(id=f"{child}:started", from_id=target, to_id=child)
            elif kind in {"result", "error"}:
                event.update(from_id=child, to_id=target if event.get("to") else None)
        elif kind == "delegation":
            event.update(id=f"delegate:{job['job_id']}", from_id=profile, to_id=target)
        elif kind == "result":
            event.update(id=f"result:{job['job_id']}", from_id=target,
                         to_id=profile if event.get("to") else None)
        elif kind == "feedback":
            event.update(from_id=profile if event.get("from") else None, to_id=target)
        event.update(profile=job.get("profile"), board=job.get("board"))
        if job.get("board") and job.get("task"):
            event["task"] = event["thread"] = f"{job['board']}:{job['task']}"
    return events
