import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id   INTEGER NOT NULL,
    text      TEXT    NOT NULL,
    kind      TEXT    NOT NULL CHECK (kind IN ('once', 'daily', 'weekdays')),
    at_time   TEXT    NOT NULL,   -- local wall-clock time, "HH:MM"
    next_run  TEXT    NOT NULL    -- UTC, "YYYY-MM-DDTHH:MM:SSZ"
);
CREATE INDEX IF NOT EXISTS idx_reminders_next_run ON reminders(next_run);
-- Free text and voice waiting for the assistant (app/assistant.py).
CREATE TABLE IF NOT EXISTS queue (
    id        INTEGER PRIMARY KEY,   -- Telegram update_id
    chat_id   INTEGER NOT NULL,
    text      TEXT,                  -- NULL until a voice message is transcribed
    file_id   TEXT,
    attempts  INTEGER NOT NULL DEFAULT 0,
    next_try  TEXT    NOT NULL       -- UTC, same format as next_run
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


@contextmanager
def connect(path: str):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(path: str) -> None:
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        if "actions" not in {c["name"] for c in conn.execute("PRAGMA table_info(queue)")}:
            conn.execute("ALTER TABLE queue ADD COLUMN actions TEXT")  # JSON: a command, needs no model


def add_reminder(path, chat_id, text, kind, at_time, next_run) -> int:
    with connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO reminders (chat_id, text, kind, at_time, next_run) VALUES (?, ?, ?, ?, ?)",
            (chat_id, text, kind, at_time, next_run),
        )
        return cur.lastrowid


def list_reminders(path, chat_id):
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM reminders WHERE chat_id = ? ORDER BY next_run", (chat_id,)
        ).fetchall()


def delete_reminder(path, chat_id, reminder_id) -> bool:
    with connect(path) as conn:
        cur = conn.execute(
            "DELETE FROM reminders WHERE id = ? AND chat_id = ?", (reminder_id, chat_id)
        )
        return cur.rowcount > 0


def due_reminders(path, now_iso):
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM reminders WHERE next_run <= ? ORDER BY next_run", (now_iso,)
        ).fetchall()


def reminder_is_still_due(path, reminder_id, expected_next_run, now_iso) -> bool:
    """Check that a selected reminder has not been snoozed since selection."""
    with connect(path) as conn:
        row = conn.execute(
            "SELECT 1 FROM reminders WHERE id = ? AND next_run = ? AND next_run <= ?",
            (reminder_id, expected_next_run, now_iso),
        ).fetchone()
        return row is not None


def set_next_run_if_unchanged(path, reminder_id, expected_next_run, next_run) -> bool:
    with connect(path) as conn:
        cur = conn.execute(
            "UPDATE reminders SET next_run = ? WHERE id = ? AND next_run = ?",
            (next_run, reminder_id, expected_next_run),
        )
        return cur.rowcount > 0


def delete_by_id_if_unchanged(path, reminder_id, expected_next_run) -> bool:
    with connect(path) as conn:
        cur = conn.execute(
            "DELETE FROM reminders WHERE id = ? AND next_run = ?",
            (reminder_id, expected_next_run),
        )
        return cur.rowcount > 0


def set_next_run(path, reminder_id, next_run) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE reminders SET next_run = ? WHERE id = ?", (next_run, reminder_id))


def snooze_reminder(path, chat_id, reminder_id, next_run) -> bool:
    """Move one of this chat's reminders to a later run time."""
    with connect(path) as conn:
        cur = conn.execute(
            "UPDATE reminders SET next_run = ? WHERE id = ? AND chat_id = ?",
            (next_run, reminder_id, chat_id),
        )
        return cur.rowcount > 0


def delete_by_id(path, reminder_id) -> None:
    with connect(path) as conn:
        conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))


def count_reminders(path) -> int:
    with connect(path) as conn:
        return conn.execute("SELECT COUNT(*) FROM reminders").fetchone()[0]


def queue_message(path, update_id, chat_id, text, file_id, now_iso, actions=None) -> None:
    with connect(path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO queue (id, chat_id, text, file_id, next_try, actions) VALUES (?, ?, ?, ?, ?, ?)",
            (update_id, chat_id, text, file_id, now_iso, actions),
        )


def next_queued(path):
    with connect(path) as conn:
        return conn.execute("SELECT * FROM queue ORDER BY id LIMIT 1").fetchone()


def set_queued_text(path, update_id, text) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE queue SET text = ? WHERE id = ?", (text, update_id))


def retry_queued(path, update_id, attempts, next_try) -> None:
    with connect(path) as conn:
        conn.execute(
            "UPDATE queue SET attempts = ?, next_try = ? WHERE id = ?", (attempts, next_try, update_id)
        )


def delete_queued(path, update_id) -> None:
    with connect(path) as conn:
        conn.execute("DELETE FROM queue WHERE id = ?", (update_id,))


def get_meta(path, key):
    with connect(path) as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None


def set_meta(path, key, value) -> None:
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
