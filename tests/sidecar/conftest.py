import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sidecar"))

MARKER = "Ты — сотрудник IT-департамента"


def iso(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def write_soul(path, profile, marker=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    header = f"# {profile} — Роль; миссия.\n\n"
    body = f"Ты — сотрудник IT-департамента Hermes. Работай по карточке.\n" if marker else "Ты — обычный профиль.\n"
    path.write_text(header + body, encoding="utf-8")


def write_config(path, effort="high", secret="super-secret-key"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"agent:\n  reasoning_effort: {effort}\napi_key: {secret}\n", encoding="utf-8")


def write_token_db(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, model TEXT, started_at REAL,"
                   " ended_at REAL, last_activity_at REAL, hidden INTEGER DEFAULT 0,"
                   " input_tokens INTEGER, output_tokens INTEGER)")
        db.executemany("INSERT INTO sessions (id, source, model, started_at, last_activity_at, input_tokens,"
                       " output_tokens) VALUES (?, 'cli', 'glm', ?, ?, ?, ?)", rows)
    return path


def make_board(directory, slug, tasks, comments=(), events=(), runs=(), links=()):
    board = directory / slug
    board.mkdir(parents=True, exist_ok=True)
    path = board / "kanban.db"
    with sqlite3.connect(path) as db:
        db.executescript(
            "CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, assignee TEXT, status TEXT,"
            " project_id TEXT, tenant TEXT, session_id TEXT, created_at REAL, started_at REAL,"
            " completed_at REAL, updated_at REAL, created_by TEXT);"
            "CREATE TABLE task_links (parent_id TEXT, child_id TEXT);"
            "CREATE TABLE task_comments (task_id TEXT, author TEXT, body TEXT, created_at REAL);"
            "CREATE TABLE task_events (task_id TEXT, kind TEXT, created_at REAL);"
            "CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, status TEXT,"
            " started_at REAL, ended_at REAL);")
        db.executemany("INSERT INTO tasks (id, title, assignee, status, created_at, started_at, updated_at,"
                       " completed_at, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                       [(*task, None) if len(task) == 8 else task for task in tasks])
        db.executemany("INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?,?,?,?)", comments)
        db.executemany("INSERT INTO task_events (task_id, kind, created_at) VALUES (?,?,?)", events)
        db.executemany("INSERT INTO task_runs (task_id, status, started_at, ended_at) VALUES (?,?,?,?)", runs)
        db.executemany("INSERT INTO task_links (parent_id, child_id) VALUES (?,?)", links)
    return path


def write_job(bridge_home, name, doc, mtime):
    job_dir = Path(bridge_home) / "jobs" / name
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "job.json").write_text(__import__("json").dumps(doc), encoding="utf-8")
    import os
    os.utime(job_dir, (mtime, mtime))
    return job_dir
