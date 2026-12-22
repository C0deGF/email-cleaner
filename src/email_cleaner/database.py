"""Local SQLite store shared by every stage: inventory, classification, review."""
import sqlite3
from pathlib import Path

from .errors import UserError

# Bump it whenever SCHEMA changes in a way existing databases cannot follow.
# New tables are fine without a bump: CREATE TABLE IF NOT EXISTS adds them.
VERSION = 2

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY, thread_id TEXT, date TEXT, bytes INTEGER,
    from_email TEXT, from_name TEXT, domain TEXT, subject TEXT, snippet TEXT,
    bulk INTEGER, sensitive INTEGER, unsubscribe TEXT, labels TEXT, sent INTEGER,
    unread INTEGER DEFAULT 0, starred INTEGER DEFAULT 0, category TEXT);
CREATE TABLE IF NOT EXISTS recipients (id TEXT, email TEXT, PRIMARY KEY (id, email));
CREATE INDEX IF NOT EXISTS ix_sender ON messages (from_email);
CREATE TABLE IF NOT EXISTS bodies (id TEXT PRIMARY KEY, text TEXT);
CREATE TABLE IF NOT EXISTS authentication (id TEXT PRIMARY KEY, result TEXT);
CREATE TABLE IF NOT EXISTS classifications (
    id TEXT PRIMARY KEY, category TEXT, action TEXT, reason TEXT,
    model TEXT, prompt TEXT, classified_at TEXT);
CREATE TABLE IF NOT EXISTS trash_log (
    id TEXT PRIMARY KEY, run TEXT, from_email TEXT, subject TEXT, date TEXT,
    restored INTEGER DEFAULT 0);
PRAGMA user_version = {VERSION};
"""


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    has_tables = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    if has_tables and version != VERSION:
        db.close()
        raise UserError(f"{path} was made by another version of email-cleaner. Delete it and run "
                        "the inventory again: it is only a local copy of your Gmail headers.")
    db.executescript(SCHEMA)
    return db


def get_meta(db: sqlite3.Connection, name: str) -> str | None:
    row = db.execute("SELECT value FROM meta WHERE name=?", (name,)).fetchone()
    return row[0] if row else None


def set_meta(db: sqlite3.Connection, **values: str) -> None:
    db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", values.items())
