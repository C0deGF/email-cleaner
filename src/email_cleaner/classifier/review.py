"""messages.csv: one row per message the AI looks at, with its answer and your decision."""
import sqlite3
from collections import Counter
from pathlib import Path

from ..inventory.decisions import temp_table
from ..inventory.report import previous_decisions, write_csv

COLUMNS = ["date", "sender", "subject", "category", "ai_action", "ai_reason", "decision",
           "link", "id"]
# Opens the message in Gmail web; u/0 is the first account signed in to the browser.
LINK = "https://mail.google.com/mail/u/0/#all/{}"


def write_messages(db: sqlite3.Connection, path: Path, ids: list[str]) -> None:
    previous = previous_decisions(path, "id")
    temp_table(db, "pool", ids)
    rows = db.execute("""
        SELECT m.date, m.from_email, m.subject, c.category, c.action, c.reason, m.id
        FROM messages m LEFT JOIN classifications c ON c.id = m.id
        WHERE m.id IN (SELECT value FROM pool)
        ORDER BY CASE c.action WHEN 'delete' THEN 0 WHEN 'keep' THEN 1 ELSE 2 END,
                 m.from_email, m.date DESC""").fetchall()
    write_csv(path, COLUMNS, [
        [(date or "")[:10], sender, subject, category or "", action or "", reason or "",
         previous.get(message_id, ""), LINK.format(message_id), message_id]
        for date, sender, subject, category, action, reason, message_id in rows])

    actions = Counter(r[4] or "unclassified" for r in rows)
    if rows:
        print(f"\nAI: {len(rows):,} messages in messages.csv — {actions['delete']:,} delete, "
              f"{actions['keep']:,} keep, {actions['unclassified']:,} not classified yet")
