"""Downloads the headers into SQLite. It can be interrupted and resumed."""
import sqlite3
import time
from collections.abc import Iterable
from datetime import UTC, datetime

from ..database import get_meta, set_meta
from ..errors import UserError
from ..gmail.client import COST_GET_FULL, Gmail
from ..gmail.messages import (
    BODY_FIELDS,
    BODY_FORMAT,
    FIELDS,
    HEADERS,
    body_text,
    to_row,
    verification,
)

BATCH = 500
CATEGORIES = {"promotions": "CATEGORY_PROMOTIONS", "social": "CATEGORY_SOCIAL",
              "updates": "CATEGORY_UPDATES", "forums": "CATEGORY_FORUMS"}


def mark(db: sqlite3.Connection, column: str, value: object, ids: Iterable[str]) -> None:
    db.executemany(f"UPDATE messages SET {column}=? WHERE id=?", ((value, i) for i in ids))


def download(db: sqlite3.Connection, gmail: Gmail, limit: int | None) -> None:
    account = gmail.profile()["emailAddress"].lower()
    previous = get_meta(db, "account")
    if previous and previous != account:
        raise UserError(f"This data folder belongs to {previous}, but you signed in as "
                        f"{account}. Use --data with another folder.")
    set_meta(db, account=account)
    db.commit()

    print(f"Querying the mailbox of {account}...", flush=True)
    remote = gmail.list_ids()
    local = {i for (i,) in db.execute("SELECT id FROM messages")}
    # Whatever is no longer in Gmail is removed from the local copy (only from the local copy).
    gone = local - set(remote)
    for table in ("messages", "recipients", "bodies", "authentication"):
        db.executemany(f"DELETE FROM {table} WHERE id=?", ((i,) for i in gone))
    local -= gone

    pending = [i for i in remote if i not in local]
    if limit is not None:
        pending = pending[:max(0, limit - len(local))]
    print(f"{len(remote):,} messages in Gmail, {len(local):,} already in the inventory, "
          f"{len(pending):,} to read.", flush=True)

    start = time.monotonic()
    for i in range(0, len(pending), BATCH):
        batch = pending[i:i + BATCH]
        for message in gmail.get_messages(batch, format="metadata", metadataHeaders=HEADERS,
                                          fields=FIELDS):
            row, recipients = to_row(message)
            db.execute(
                "INSERT OR REPLACE INTO messages (id, thread_id, date, bytes, from_email, "
                "from_name, domain, subject, snippet, bulk, sensitive, unsubscribe, labels, "
                "sent) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            db.executemany("INSERT OR IGNORE INTO recipients VALUES (?,?)", recipients)
        db.commit()
        done = i + len(batch)
        remaining = (time.monotonic() - start) / done * (len(pending) - done)
        print(f"\r  {done:,}/{len(pending):,}  ~{remaining / 60:.0f} min left   ",
              end="", flush=True)
    if pending:
        print()

    # State that changes over time: fully refreshed on every run.
    print("Updating read, starred and category flags...", flush=True)
    unread, starred = gmail.list_ids(labelIds="UNREAD"), gmail.list_ids(labelIds="STARRED")
    categories = {name: gmail.list_ids(labelIds=label) for name, label in CATEGORIES.items()}
    db.execute("UPDATE messages SET unread=0, starred=0, category=NULL")
    mark(db, "unread", 1, unread)
    mark(db, "starred", 1, starred)
    for name, ids in categories.items():
        mark(db, "category", name, ids)
    db.commit()

    stored = db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    # The trash command refuses to work from a partial inventory.
    set_meta(db, complete=str(int(stored == len(remote))),
             synced_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"))
    db.commit()
    expected = len(local) + len(pending)
    if stored < expected:
        print(f"Warning: Gmail did not return {expected - stored:,} messages. "
              "Run again to retry them.")
    if stored < len(remote):
        print("PARTIAL inventory: older sent messages are missing, so some of your contacts may "
              "be unprotected. Only make decisions with the full inventory.")


def download_bodies(db: sqlite3.Connection, gmail: Gmail, ids: list[str]) -> None:
    """Fetch the text of the messages the AI will read, and what Gmail verified about
    their sender, once each. Resumable too."""
    if get_meta(db, "body_format") != str(BODY_FORMAT):
        # The texts were extracted differently: get them again.
        db.execute("DELETE FROM bodies")
        set_meta(db, body_format=str(BODY_FORMAT))
        db.commit()
    have = {i for (i,) in db.execute("SELECT id FROM bodies")}
    pending = [i for i in ids if i not in have]
    if not pending:
        return
    print(f"Reading the text of {len(pending):,} messages for the AI...", flush=True)
    start = time.monotonic()
    for i in range(0, len(pending), BATCH):
        batch = pending[i:i + BATCH]
        for m in gmail.get_messages(batch, COST_GET_FULL, format="full", fields=BODY_FIELDS):
            db.execute("INSERT OR REPLACE INTO bodies VALUES (?,?)", (m["id"], body_text(m)))
            db.execute("INSERT OR REPLACE INTO authentication VALUES (?,?)",
                       (m["id"], verification(m)))
        db.commit()
        done = i + len(batch)
        remaining = (time.monotonic() - start) / done * (len(pending) - done)
        print(f"\r  {done:,}/{len(pending):,}  ~{remaining / 60:.0f} min left   ",
              end="", flush=True)
    print()
