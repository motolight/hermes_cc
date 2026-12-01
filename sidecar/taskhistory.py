"""Per-card chronology: one card's life assembled from the evidence that already exists.

A kanban card records its own history (``task_events``, ``task_comments`` and the task
row), and a Pi job delegated for that card records its lifecycle in the native
``job.json``.  This module reads those sources read-only — the same access pattern as
``kanban.py`` and ``comms.py`` — and merges them into one chronological entry list per
card, oldest first, so the UI can open a card and read how it was created, delegated,
worked on, woken and returned for rework.

Nothing here invents an event: an entry exists because a row or a job field says so.
Secrets never leave their source — every free-text field passes through the same
redaction and length limits the card-detail reader applies, and ``job.json`` is read
field by field so that ``env_snapshot``, which carries credentials, is never parsed.
``wake.json`` is never opened at all: it holds webhook secrets.  Heartbeat events are
dropped as liveness noise, because they say nothing beyond "the worker was alive",
which the job's own activity already says.
"""

import json
import base64
import hashlib
import re
import sqlite3
import time
from pathlib import Path

from comms import comment_body, comment_kind, comment_recipient, correlate_pi_events
from kanban import BOARD_SLUG, _at, _detail_json, _detail_text, _task_label, board_registry
from pi_integration import MAX_JOB_BYTES, bounded_json, enumerate_jobs, attach_transcripts, bridge_node
from safe_text import display_text
from team import KANBAN_REF, OPEN_PI_STATUSES, PROFILE_NAME, parse_job, job_timing
from telemetry import SECRET_LIKE as _SECRET, label, open_db, timestamp, utc

# Entry text limits, mirroring the card-detail limits the text came from.
DETAIL_LIMIT = 400
TEXT_LIMIT = 16 * 1024
TITLE_LIMIT = 200
ARTIFACT_LIMIT = 200
# A comment counts as live traffic for this long after it was written; afterwards the
# entry stays in the history but is no longer drawn as an active relation.
MESSAGE_ACTIVE_WINDOW_S = 45
TERMINAL_CARD_STATUSES = frozenset({"done", "archived"})

# /task/history: one card, bounded but roomy.
MAX_ENTRIES = 400
MAX_EVENTS_PER_CARD = 400
MAX_COMMENTS_PER_CARD = 200
# A card's own text rows are read bounded, the way the comment scan reads them: one
# oversized comment body must not become the price of every refresh's preview.
ROW_SCAN_CHARS = 24 * 1024
TEXT_COLUMNS = frozenset({"payload", "body"})
# /snapshot: a preview of the recently active cards a board already lists.
SNAPSHOT_CARDS = 8
SNAPSHOT_ENTRIES_PER_CARD = 10
SNAPSHOT_TEXT_LIMIT = 200
SNAPSHOT_JOB_SCAN = 120
SNAPSHOT_HISTORY_BYTES = 40 * 1024
# A preview may only look at the newest job directories, not all 400 of them.
MAX_HISTORY_JOBS = 512

# A reference is a card id, a node id or a row id: built only from parts this module
# already validated, so the pattern below is a guard against a mistake, not a filter.
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:#/-]{0,119}\Z")
TASK_FIELDS = ("id", "title", "assignee", "status", "created_by", "created_at",
               "started_at", "completed_at", "result")
# task_events.kind -> entry kind.  Anything unlisted is a status transition that keeps
# its own event name in the text, because the event table records transitions only.
EVENT_KINDS = {
    "created": "created", "claimed": "claimed", "reclaimed": "claimed",
    "promoted": "promoted", "review_requested": "promoted", "changes_requested": "rework",
    "assigned": "claimed", "scheduled": "promoted", "unblocked": "promoted",
    "worker_bound": "bound", "worker_result": "result",
    "completed": "result", "decomposed": "status", "linked": "status",
}
# Liveness pings and bookkeeping: no information beyond "the worker was alive".
NOISE_KINDS = frozenset({"heartbeat", "attached"})
# A "commented" event carries only {author, len}; the task_comments row states the
# same fact and carries the body, so the event would be a bodyless duplicate.
DUPLICATE_KINDS = frozenset({"commented"})
# The most specific thing an event row says about itself, in the order it is asked for.
EVENT_TEXT_KEYS = ("reason", "summary", "message", "detail", "last_output")
ARTIFACT_FIELD = re.compile(r"(?:artifact|report|result)\s*(?:at|is)\s+(\S+)", re.IGNORECASE)
_PATH_SHAPE = re.compile(r"/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)+")


def reference(board, task_id):
    """The ``<board>:<task_id>`` id comms and edges use, or None if the pair is malformed."""
    if not isinstance(board, str) or not BOARD_SLUG.fullmatch(board):
        return None
    task = _task_label(task_id)
    return f"{board}:{task}" if task else None


def _ref(value):
    """A card, node or row reference, or None when it is not a plain safe token."""
    if not isinstance(value, str) or not REF.fullmatch(value) or _SECRET.search(value):
        return None
    return value


def _profile(value):
    """A profile name the roster could plausibly contain, or None."""
    name = label(value)
    return name if name and PROFILE_NAME.fullmatch(name) else None


def entry(at, kind, *, actor=None, target=None, text=None, source, active, ref):
    """One chronological entry, with exactly the fields the contract fixes."""
    result = {"at": at, "kind": kind, "actor": _ref(actor), "target": _ref(target),
            "text": display_text(text, TEXT_LIMIT, single_line=False) if text else None,
            "source": source, "active": bool(active), "ref": _ref(ref)}
    if isinstance(text, str) and len(text) > TEXT_LIMIT:
        result["text_truncated"] = True
    return result


def _clip(value, limit):
    """Sanitized text through the card-detail redactor, clipped, or None."""
    clean = _detail_text(value)
    return clean.strip()[:limit] if clean else None


def _text(value):
    return _clip(value, DETAIL_LIMIT)


def _artifact(value):
    """A path the source names, kept only when it really looks like a plain path."""
    text = value if isinstance(value, str) else ""
    path = text.strip().rstrip(".,:;!?)]}>`\"'")
    if not path.startswith("/") or len(path) > ARTIFACT_LIMIT or not _detail_text(path):
        return None
    return path if _PATH_SHAPE.search(path) else None


def _names_artifact(body):
    """The artifact a callback comment points at, if it names one."""
    text = display_text(body, TEXT_LIMIT, single_line=True) or ""
    match = ARTIFACT_FIELD.search(text)
    return match[1] if match else None


def job_reference(doc):
    """``(board, task_id)`` a raw job.json binds to through its ``[kanban:…]`` label."""
    if not isinstance(doc, dict):
        return None, None
    for key in ("task", "task_preview"):
        value = doc.get(key)
        if isinstance(value, str):
            match = KANBAN_REF.search(value[:4096])
            if match:
                return match.group(1), match.group(2)
    return None, None


def _entry_from_comment(row, *, card, assignee, card_open, now):
    """One task_comments row as a history entry."""
    at = _at(row.get("created_at"))
    ident, epoch = row.get("id"), timestamp(row.get("created_at"))
    if at is None or epoch is None or not isinstance(ident, int) or ident <= 0:
        return None
    raw = row.get("body") or ""
    kind = {"delegation": "delegate", "result": "result", "feedback": "rework",
            "wake": "wake", "message": "comment"}[comment_kind(raw)]
    author = _ref(row.get("author"))
    text = _detail_text(raw)
    if kind == "result":
        # A callback's value is the artifact it points at; keep the path, drop the prose.
        text = _detail_text(raw)
    result = entry(at, kind, actor=author, target=comment_recipient(raw, author),
                 text=text, source="kanban",
                 active=0 <= now - epoch <= MESSAGE_ACTIVE_WINDOW_S,
                 ref=f"{card}#c{ident}")
    if row.get("body_truncated"):
        result["text_truncated"] = True
    return result


def _entry_from_event(row, *, actor, card_open):
    """One task_events row as a history entry, or None when it says nothing.

    The event table names no author, so an event's actor is the card's assignee: the
    worker that owns the run the event was written for.  Nothing else is inferred.
    """
    ident, at, kind = row.get("id"), _at(row.get("created_at")), label(row.get("kind"))
    if ident is None or at is None or kind is None or kind in NOISE_KINDS or kind in DUPLICATE_KINDS:
        return None
    payload = _detail_json(row.get("payload"))
    event_actor = next((_ref(payload.get(key)) for key in ("author", "actor", "profile")
                        if _ref(payload.get(key))), None)
    result = entry(at, EVENT_KINDS.get(kind, "status"), actor=event_actor, target=None,
                 text=_event_text(row, payload), source="kanban", active=False,
                 ref=f"e{ident}")
    if row.get("payload_truncated"):
        result["text_truncated"] = True
    return result


def _event_text(row, payload):
    """The most specific thing an event row says about itself."""
    text = next((clean for key in EVENT_TEXT_KEYS
                 if (clean := _detail_text(payload.get(key)))), None)
    if payload.get("exit_code") is not None:
        fact = f"exit_code={payload['exit_code']}"
        text = f"{text} ({fact})" if text else fact
    if text is None and type(payload.get("run_id")) is int:
        text = f"run {payload['run_id']}"
    return text or label(row.get("kind")) or ""


def _job_entries(doc, *, now):
    """A raw job.json as history entries: its lifecycle, wake arrival and rework rounds."""
    if not isinstance(doc, dict):
        return []
    job_id = label(doc.get("job_id")) or "unknown"
    origin = doc.get("origin") if isinstance(doc.get("origin"), dict) else {}
    wake = doc.get("wake") if isinstance(doc.get("wake"), dict) else {}
    queue = doc.get("queue") if isinstance(doc.get("queue"), dict) else {}
    delivery = doc.get("delivery") if isinstance(doc.get("delivery"), dict) else {}
    actor = _profile(origin.get("profile"))
    status = label(doc.get("status")) or "unknown"
    open_job = status in OPEN_PI_STATUSES
    timing = job_timing(doc, now)
    created = timing["created"] if timing["created"] is not None else timestamp(queue.get("queued_at"))
    started, finished = timing["started"], timing["finished"]
    updated = timestamp(doc.get("updated_at"))
    entries = []

    def add(epoch, kind, text, *, target=job_id, actor_value=actor, active=None):
        if epoch is None:
            return
        entries.append(entry(utc(epoch), kind, actor=actor_value, target=target, text=text,
                             source="bridge", active=open_job if active is None else active,
                             ref=job_id))

    if created is not None:
        # What happened then was that the job was created; what it became is a later
        # entry.  Stamping the current status here would open a finished job's timeline
        # with its own ending.
        add(created, "job", "job created")
    if started is not None:
        add(started, "job", "job started")
    arrival = ("delivered" if wake.get("delivered") else "routed" if wake.get("routed")
               else "attempted" if delivery.get("attempted") else None)
    if arrival:
        at = timestamp(wake.get("at")) or timestamp(delivery.get("at")) or finished or updated
        # Only a wake that actually arrived is a live relation; a hand-off the gateway
        # merely took over, or a delivery that was only attempted, is a past event.  The
        # graph edge of the same job applies the same rule.
        delivery_at = timestamp(wake.get("at")) or timestamp(delivery.get("at"))
        add(at, "wake", f"wake {arrival}", actor_value=job_id, target=actor,
            active=arrival == "delivered" and delivery_at is not None and 0 <= now - delivery_at <= MESSAGE_ACTIVE_WINDOW_S)
    if finished is not None and not open_job:
        add(finished, "job", f"job {status}", active=False)
        if isinstance(doc.get("final_result"), str) and doc["final_result"].strip():
            recipient = actor if delivery.get("ok") is True and delivery.get("attempted") is True else None
            add(finished, "result", doc["final_result"], actor_value=job_id, target=recipient, active=False)
    elif updated is not None and status in ("cancelled", "canceled"):
        add(updated, "job", "job cancelled", active=False)
    for index, feedback in enumerate(doc.get("feedbacks") if isinstance(doc.get("feedbacks"), list) else []):
        if not isinstance(feedback, dict):
            continue
        at = timestamp(feedback.get("at")) or updated
        if at is None or not _detail_text(feedback.get("text")):
            continue
        feedback_origin = feedback.get("origin") if isinstance(feedback.get("origin"), dict) else {}
        entries.append(entry(utc(at), "rework", actor=_profile(feedback_origin.get("profile")), target=job_id,
                             text=_detail_text(feedback.get("text")), source="bridge",
                             active=open_job, ref=f"{job_id}#f{index}"))
    return entries


def _task_row(db, board, task_id):
    """The task row itself, projected onto the columns the live schema declares."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
    wanted = [name for name in TASK_FIELDS if name in columns]
    if "id" not in wanted:
        return None
    project = [f"substr({name},1,{ROW_SCAN_CHARS}) AS {name}" if name in {"result", "title"} else name
               for name in wanted]
    row = db.execute(f"SELECT {', '.join(project)} FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return None
    task = {name: row[name] for name in wanted}
    task["board"] = board
    return task


def _rows(db, table, task_id, fields, limit, before=None, ref_prefix=""):
    """Newest rows of one child table, ``(rows, truncated)``, columns schema-checked."""
    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    if not {"task_id", "created_at"} <= columns:
        return [], False
    ident = "id" if "id" in columns else "rowid"
    # SQLite REAL can hold finer precision than ISO microseconds. Compare the same
    # canonical timestamp used by the cursor *before* LIMIT, including tied row refs.
    db.create_function("hcc_history_at", 1, lambda value: utc(timestamp(value)), deterministic=True)
    # The identity and the timestamp are what every entry is built from, so they are
    # projected whether or not the caller asked for them; asking twice is not a reason
    # to name a column twice either.
    wanted = [name for name in fields if name in columns and name not in {"created_at", "id"}]
    project = [f"substr({name}, 1, {ROW_SCAN_CHARS}) AS {name}" if name in TEXT_COLUMNS else name
               for name in wanted]
    project += [f"length({name}) > {ROW_SCAN_CHARS} AS {name}_truncated"
                for name in wanted if name in TEXT_COLUMNS]
    clause, values = (" AND kind NOT IN ('heartbeat', 'attached', 'commented')"
                      if table == "task_events" and "kind" in columns else ""), [task_id]
    if before:
        at, source_name, ref = before[:3]
        clause += (f" AND (hcc_history_at(created_at) < ? OR (hcc_history_at(created_at) = ? AND "
                  f"('kanban' < ? OR ('kanban' = ? AND (? || CAST({ident} AS TEXT)) <= ?))))")
        values.extend((at, at, source_name, source_name, ref_prefix, ref))
    values.append(limit + 1)
    rows = db.execute(f"SELECT {ident} AS id, created_at{', ' + ', '.join(project) if project else ''}"
                      f" FROM {table} WHERE task_id = ?{clause} ORDER BY hcc_history_at(created_at) DESC, CAST({ident} AS TEXT) DESC LIMIT ?",
                      values).fetchall()
    return [dict(row) for row in rows[:limit]], len(rows) > limit


def board_databases(home, deadline):
    """``{slug: kanban.db}`` for every board the registry found, archived included."""
    entries, _limited = board_registry(Path(home), deadline)
    return {slug: path for slug, path, _archived, _name in entries}


def _card_rows(db, board, task_id, before=None):
    """One card's rows from an already open board database, or None if it has none."""
    task = _task_row(db, board, task_id)
    if task is None:
        return None
    events, events_limited = _rows(db, "task_events", task_id,
                                   ("kind", "payload", "run_id"), MAX_EVENTS_PER_CARD, before, "e")
    comments, comments_limited = _rows(db, "task_comments", task_id,
                                       ("author", "body"), MAX_COMMENTS_PER_CARD, before, f"{board}:{task_id}#c")
    return task, events, comments, events_limited or comments_limited


def card_detail(home, board, task_id, deadline, path=None, before=None):
    """One card's own rows: ``(task, events, comments, limited)``.

    ``task`` is None when the board or the card does not exist, so the caller can
    answer the way ``/kanban/task`` does.  ``path`` is where the board's database lives,
    for a caller that resolved the registry already: looking it up costs a directory
    walk, which is a fair price for one card and not for eight.
    """
    path = path if path is not None else board_databases(home, deadline).get(board)
    if path is None:
        return None, [], [], False
    try:
        with open_db(path, deadline) as db:
            found = _card_rows(db, board, task_id, before)
    except (OSError, ValueError, sqlite3.Error):
        return None, [], [], False
    return found if found is not None else (None, [], [], False)


def job_documents(jobs_dir, board, task_id, deadline, limit=MAX_HISTORY_JOBS):
    """Every readable raw job.json whose task label names this card.

    Returns ``(documents, limited)``.  Only job directories are read; ``wake.json``
    (webhook secrets) is never opened and ``env_snapshot`` is never parsed.
    """
    if jobs_dir is None:
        return [], False
    root, limited, notes = Path(jobs_dir), False, set()
    try:
        keys = enumerate_jobs(root, notes, deadline)
    except (OSError, ValueError):
        return [], True
    limited = bool(notes) or len(keys) > limit
    documents = []
    for key in keys[:limit]:
        if time.monotonic() >= deadline:
            limited = True
            break
        try:
            doc = bounded_json(root, (key, "job.json"), MAX_JOB_BYTES)
        except (OSError, ValueError):
            limited = True
            continue
        if isinstance(doc, dict) and job_reference(doc) == (board, task_id):
            documents.append(doc)
    return documents, limited


def assemble(task, events, comments, documents, *, now, entries=MAX_ENTRIES, with_row=True):
    """Merge a card's rows and its jobs into chronological entries, oldest first.

    ``with_row`` keeps or drops the three entries the task row itself states (created,
    started, finished).  A snapshot preview omits them because the card list already
    shows the card's status and timestamps; the full history of one card states them.
    """
    card = reference(task.get("board"), task.get("id"))
    status = label(task.get("status")) or "unknown"
    card_open = status not in TERMINAL_CARD_STATUSES
    assignee = _task_label(task.get("assignee"))
    # The event table states the card's beginning and its claim as its own rows, and a
    # row does not say anything the card header does not already show.  State those two
    # from the task row only where the events are silent; a finished card's result stays,
    # because the artifact it left is nowhere else.
    from_events = {EVENT_KINDS.get(label(row.get("kind")) or "", "status") for row in events or ()}
    rows = []
    if with_row:
        created, started, finished = (_at(task.get(key))
                                      for key in ("created_at", "started_at", "completed_at"))
        if created and "created" not in from_events:
            rows.append(entry(created, "created", actor=_task_label(task.get("created_by")),
                              target=assignee, text=_clip(task.get("title"), TITLE_LIMIT),
                              source="kanban", active=False, ref="task"))
        if started and "claimed" not in from_events:
            rows.append(entry(started, "claimed", actor=assignee, text="work started",
                              source="kanban", active=False, ref="task"))
        if finished:
            rows.append(entry(finished, "result", actor=assignee,
                              text=_detail_text(task.get("result")) or f"status {status}",
                              source="kanban", active=False, ref="task"))
    rows += [item for row in events
             if (item := _entry_from_event(row, actor=assignee, card_open=card_open))]
    rows += [item for row in comments
             if (item := _entry_from_comment(row, card=card, assignee=assignee,
                                             card_open=card_open, now=now))]
    for doc in documents:
        rows.extend(_job_entries(doc, now=now))
    rows.sort(key=lambda item: item["at"] or "")
    unique, seen = [], set()
    for item in rows:
        key = (item["at"], item["kind"], item["source"], item["ref"], item["text"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    truncated = len(unique) > entries
    kept = unique[-entries:] if truncated else unique
    stats = {"card_status": status, "truncated": truncated, "assembled": len(unique),
             "noise": sum(1 for row in events if label(row.get("kind")) in NOISE_KINDS)}
    return kept, stats


def history_key(item):
    return (item.get("at") or "", item.get("source") or "", item.get("ref") or "",
            item.get("kind") or "", hashlib.sha256((item.get("text") or "").encode()).hexdigest())


def decode_cursor(value):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 1024:
            raise ValueError
        decoded = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        if not isinstance(decoded, list) or len(decoded) != 5 or not all(isinstance(item, str) for item in decoded):
            raise ValueError
        if timestamp(decoded[0]) is None or decoded[1] not in {"kanban", "bridge", "pi-session"}:
            raise ValueError
        return tuple(decoded)
    except (ValueError, UnicodeError, TypeError):
        raise ValueError("invalid history cursor") from None


def subagent_history(documents, pi_sessions, now, deadline):
    if pi_sessions is None:
        return [], []
    jobs = [(bridge_node(doc.get("job_id"), doc, {}, False, {}, now), doc)
            for doc in documents if label(doc.get("job_id"))]
    events, missing, limits = [], set(), set()
    attach_transcripts(jobs, Path(pi_sessions), [], [], events, missing, limits, deadline)
    correlate_pi_events(events, [parse_job(doc["job_id"], doc, now) for _, doc in jobs])
    rows = []
    for event in events:
        at = timestamp(event.get("at"))
        if at is None:
            continue
        result = entry(utc(at), "delegate" if event.get("kind") == "delegation" else event.get("kind"),
                       actor=event.get("from_id"), target=event.get("to_id"), text=event.get("body"),
                       source="pi-session", active=0 <= now - at <= MESSAGE_ACTIVE_WINDOW_S, ref=event.get("id"))
        if isinstance(event.get("body"), str) and event["body"].endswith("…"):
            result["text_truncated"] = True
        rows.append(result)
    return rows, sorted(missing | limits)


def task_history(home, jobs_dir, board, task_id, now, deadline, cursor=None, pi_sessions=None):
    """Full history of one card: ``(payload, reason)``.

    ``payload`` is None when the board or the card does not exist, and ``reason`` then
    says which of the two is missing, so the endpoint answers like ``/kanban/task``.
    """
    before = decode_cursor(cursor)
    task, events, comments, limited = card_detail(home, board, task_id, deadline, before=before)
    if task is None:
        known = {slug for slug, _path, _archived, _name in board_registry(Path(home), deadline)[0]}
        reason = "unknown_board" if board not in known else "unknown_card"
        return None, reason
    documents, jobs_limited = job_documents(jobs_dir, board, task_id, deadline)
    entries, stats = assemble(task, events, comments, documents, now=now, entries=MAX_EVENTS_PER_CARD + MAX_COMMENTS_PER_CARD + MAX_HISTORY_JOBS * 8)
    child_entries, child_limits = subagent_history(documents, pi_sessions, now, deadline)
    entries.extend(child_entries)
    entries = sorted((item for item in entries if before is None or history_key(item) < before), key=history_key)
    more = limited or len(entries) > 100
    entries = entries[-100:]
    while len(entries) > 1 and len(json.dumps(entries, ensure_ascii=False).encode()) > 400 * 1024:
        entries.pop(0)
        more = True
    next_cursor = (base64.urlsafe_b64encode(json.dumps(history_key(entries[0])).encode()).decode().rstrip("=")
                   if entries and more else None)
    return {"board": board, "task_id": task["id"], "task": reference(board, task["id"]),
            "title": _clip(task.get("title"), TITLE_LIMIT), "status": stats["card_status"],
            "assignee": _task_label(task.get("assignee")),
            "entries": entries, "count": len(entries),
            "truncated": bool(more or jobs_limited or child_limits or stats["truncated"] or any(item.get("text_truncated") for item in entries)),
            "next_cursor": next_cursor,
            "source_limits": (["Pi job scan exceeded its time or record budget"] if jobs_limited else []) + child_limits,
            "stats": {"assembled": stats["assembled"], "noise": stats["noise"],
                      "jobs": len(documents), "events": len(events), "comments": len(comments)}}, "ok"


def recent_cards(tasks, limit=SNAPSHOT_CARDS):
    """The most recently active cards of a snapshot's task list, newest first."""
    cards = []
    for task in tasks or ():
        board, _, task_id = str(task.get("id") or "").partition(":")
        card = reference(board, task_id)
        if card:
            cards.append((str(task.get("updatedAt") or ""), card, board, task_id))
    cards.sort(key=lambda item: (item[0], item[1]), reverse=True)
    picked, seen = [], set()
    for _, card, board, task_id in cards:
        if card not in seen:
            seen.add(card)
            picked.append((board, task_id))
        if len(picked) >= limit:
            break
    return picked


def snapshot_history(home, jobs_dir, tasks, now, deadline):
    """Preview histories for the recently active cards, keyed by ``<board>:<task_id>``.

    Every cap here is a budget rather than a filter: the newest events and comments of
    each card, the newest job directories, the newest cards.  A card that cannot be
    read is simply absent, never replaced by a guessed entry.

    The preview reads one board database per board it previews, not one per card: the
    recently active cards of a busy team sit on two or three boards, and a refresh costs
    the graph too much to walk the registry and open a database eight times over.
    """
    wanted = {}
    for board, task_id in recent_cards(tasks):
        wanted.setdefault(board, []).append(task_id)
    databases = board_databases(home, deadline)
    history = {}
    for board, idents in wanted.items():
        # Boards are visited in newest-card order, so a deadline that expires mid-read
        # leaves the newest previews in place and drops the oldest ones.
        path = databases.get(board)
        if path is None:
            continue
        try:
            with open_db(path, deadline) as db:
                rows = []
                for ident in idents:
                    if time.monotonic() >= deadline:
                        break
                    found = _card_rows(db, board, ident)
                    if found is not None:
                        rows.append((ident, found))
        except (OSError, ValueError, sqlite3.Error):
            continue
        for ident, (task, events, comments, _limited) in rows:
            if time.monotonic() >= deadline:
                break
            documents, jobs_limited = job_documents(jobs_dir, board, ident, deadline, limit=SNAPSHOT_JOB_SCAN)
            entries, stats = assemble(task, events, comments, documents, now=now,
                                      entries=SNAPSHOT_ENTRIES_PER_CARD, with_row=False)
            if not entries:
                continue
            preview_clipped = False
            for item in entries:
                text = item.get("text")
                if isinstance(text, str) and len(text) > SNAPSHOT_TEXT_LIMIT:
                    item["text"] = display_text(text, SNAPSHOT_TEXT_LIMIT, single_line=True)
                    item["text_truncated"] = True
                    preview_clipped = True
            history[reference(board, task["id"])] = {
                "count": len(entries),
                "newest_at": max((item["at"] for item in entries if item["at"]), default=None),
                "active_count": sum(1 for item in entries if item["active"]),
                # The preview is a window, not a census: say when the card has more than
                # the window shows, so a reader asks /task/history instead of concluding.
                "truncated": bool(stats["truncated"] or _limited or jobs_limited or preview_clipped),
                "entries": entries,
            }
    return _fit(history)


def _fit(history):
    """Keep the whole history key inside its byte budget.

    The oldest card shaves its window first, one entry at a time, and only when every
    window is down to a single entry does a card leave the response altogether: a preview
    that says "this card is open, and here is its last event" is still a node in the
    graph, while a card the key dropped is simply nowhere on it.  Within a card the oldest
    entry goes, so what the graph is working on now keeps the newest bytes.
    """
    def size():
        return len(json.dumps(history, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))

    def oldest_first():
        return sorted(history, key=lambda key: (history[key]["newest_at"] or "", key))

    def shave(key):
        card = history[key]
        card["entries"] = card["entries"][1:]
        card["count"] = len(card["entries"])
        card["active_count"] = sum(1 for item in card["entries"] if item["active"])
        # Whatever the budget took away is more the card has to tell, and /task/history
        # is where the reader goes for it.
        card["truncated"] = True
        card["newest_at"] = max((item["at"] for item in card["entries"] if item["at"]), default=None)

    while history and size() > SNAPSHOT_HISTORY_BYTES:
        for key in oldest_first():
            if len(history[key]["entries"]) > 1:
                shave(key)
                break
        else:
            break
    while history and size() > SNAPSHOT_HISTORY_BYTES:
        history.pop(oldest_first()[0])
    return history
