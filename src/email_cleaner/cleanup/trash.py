"""Moves the approved messages to Gmail's Trash, with a log to undo it.

It only ever adds or removes the TRASH label. Gmail deletes trashed messages for good
after 30 days; until then `restore` brings them back.
"""
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ..database import get_meta
from ..errors import UserError
from ..gmail.client import COST_BATCH_MODIFY, Gmail
from ..inventory.report import QUERY, previous_decisions, suggest
from ..settings import Settings

BATCH = 1000  # batchModify limit
DECISIONS = {"delete", "review", "ai", "keep"}


@dataclass(frozen=True)
class Message:
    id: str
    sender: str
    subject: str
    date: str | None
    bytes: int


def decisions(db: sqlite3.Connection, csv_path: Path, settings: Settings) -> dict[str, str]:
    """Final decision per sender: what you wrote in senders.csv, otherwise the suggestion."""
    written = {s: d.lower() for s, d in previous_decisions(csv_path).items()}
    wrong = sorted(set(written.values()) - DECISIONS)
    if wrong:
        raise UserError(f"Unknown values in the decision column of {csv_path.name}: "
                        f"{', '.join(wrong)}. Use one of: {', '.join(sorted(DECISIONS))}.")
    db.row_factory = sqlite3.Row
    return {r["sender"]: written.get(r["sender"]) or suggest(r, settings)[0]
            for r in db.execute(QUERY)}


def plan(db: sqlite3.Connection, csv_path: Path, settings: Settings) -> list[Message]:
    """Every message from a "delete" sender, except starred ones and the ones whose
    subject looks like an invoice, order or appointment (those go to the AI)."""
    if get_meta(db, "complete") != "1":
        raise UserError("The inventory is partial or out of date. Run the inventory again "
                        "without --limit first: without your older sent mail, some of your "
                        "contacts could be deleted.")
    chosen = [s for s, d in decisions(db, csv_path, settings).items() if d == "delete"]
    db.execute("CREATE TEMP TABLE IF NOT EXISTS chosen (sender TEXT PRIMARY KEY)")
    db.execute("DELETE FROM chosen")
    db.executemany("INSERT INTO chosen VALUES (?)", ((s,) for s in chosen))
    rows = db.execute("""
        SELECT id, from_email, subject, date, bytes FROM messages
        WHERE from_email IN (SELECT sender FROM chosen) AND sent=0 AND sensitive=0 AND starred=0
        ORDER BY from_email, date""").fetchall()
    return [Message(*r) for r in rows]


def show(messages: list[Message], synced_at: str | None) -> None:
    count, size = Counter(m.sender for m in messages), sum(m.bytes for m in messages)
    print(f"\n{len(messages):,} messages from {len(count):,} senders ({size / 1e6:,.0f} MB) "
          f"would go to the Trash. Inventory from {synced_at or 'unknown date'}.")
    print("Starred messages and the ones that look like invoices, orders or appointments are "
          "left out.\n")
    for sender, n in count.most_common(15):
        print(f"  {n:>6,}  {sender[:60]}")
    if len(count) > 15:
        print(f"  ... and {len(count) - 15:,} more senders (see senders.csv)")


def _check_account(db: sqlite3.Connection, gmail: Gmail) -> None:
    account, owner = gmail.profile()["emailAddress"].lower(), get_meta(db, "account")
    if account != owner:
        raise UserError(f"You signed in as {account}, but this inventory belongs to {owner}.")


def execute(db: sqlite3.Connection, gmail: Gmail, messages: list[Message]) -> str:
    """Move the messages to the Trash. Returns the run id that restore accepts."""
    _check_account(db, gmail)
    run = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for i in range(0, len(messages), BATCH):
        batch = messages[i:i + BATCH]
        # Log first: if anything fails afterwards, restoring a message that was never
        # trashed is harmless, while a trashed message missing from the log is not.
        db.executemany(
            "INSERT OR REPLACE INTO trash_log (id, run, from_email, subject, date) "
            "VALUES (?,?,?,?,?)", [(m.id, run, m.sender, m.subject, m.date) for m in batch])
        db.commit()
        gmail.post("messages/batchModify", COST_BATCH_MODIFY,
                   {"ids": [m.id for m in batch], "addLabelIds": ["TRASH"]})
        db.executemany("DELETE FROM messages WHERE id=?", ((m.id,) for m in batch))
        db.commit()
        print(f"\r  {i + len(batch):,}/{len(messages):,} moved to the Trash", end="", flush=True)
    print()
    return run


def restore(db: sqlite3.Connection, gmail: Gmail, run: str | None) -> tuple[str, int]:
    """Take a trash run (the last one by default) out of the Trash. Returns (run, count)."""
    runs = [r for (r,) in db.execute(
        "SELECT DISTINCT run FROM trash_log WHERE restored=0 ORDER BY run")]
    if not runs:
        raise UserError("There is nothing to restore.")
    run = run or runs[-1]
    if run not in runs:
        raise UserError(f"No trash run {run} to restore. Runs: {', '.join(runs)}")
    _check_account(db, gmail)
    ids = [i for (i,) in db.execute(
        "SELECT id FROM trash_log WHERE run=? AND restored=0", (run,))]
    for i in range(0, len(ids), BATCH):
        batch = ids[i:i + BATCH]
        gmail.post("messages/batchModify", COST_BATCH_MODIFY,
                   {"ids": batch, "removeLabelIds": ["TRASH"]})
        db.executemany("UPDATE trash_log SET restored=1 WHERE id=?", ((m,) for m in batch))
        db.commit()
    return run, len(ids)
