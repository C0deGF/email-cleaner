"""Final decisions: what you wrote in the CSVs, otherwise the suggestion."""
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from ..errors import UserError
from ..settings import Settings
from .report import QUERY, previous_decisions, suggest

SENDER_DECISIONS = {"delete", "review", "ai", "keep"}
MESSAGE_DECISIONS = {"delete", "keep"}


def written(path: Path, key: str, valid: set[str]) -> dict[str, str]:
    """The decision column of a CSV, lowercased. Unknown values stop everything."""
    found = {k: d.lower() for k, d in previous_decisions(path, key).items()}
    wrong = sorted(set(found.values()) - valid)
    if wrong:
        raise UserError(f"Unknown values in the decision column of {path.name}: "
                        f"{', '.join(wrong)}. Use one of: {', '.join(sorted(valid))}.")
    return found


def sender_decisions(db: sqlite3.Connection, csv_path: Path,
                     settings: Settings) -> dict[str, str]:
    """Final decision per sender: what you wrote in senders.csv, otherwise the suggestion."""
    yours = written(csv_path, "sender", SENDER_DECISIONS)
    db.row_factory = sqlite3.Row
    return {r["sender"]: yours.get(r["sender"]) or suggest(r, settings)[0]
            for r in db.execute(QUERY)}


def temp_table(db: sqlite3.Connection, name: str, values: Iterable[str]) -> None:
    db.execute(f"CREATE TEMP TABLE IF NOT EXISTS {name} (value TEXT PRIMARY KEY)")
    db.execute(f"DELETE FROM {name}")
    db.executemany(f"INSERT OR IGNORE INTO {name} VALUES (?)", ((v,) for v in values))


def ai_pool(db: sqlite3.Connection, csv_path: Path, settings: Settings) -> list[str]:
    """IDs of the messages the AI looks at, newest first: every message of an "ai" sender,
    and the sensitive messages of "delete" and "review" senders."""
    final = sender_decisions(db, csv_path, settings)
    temp_table(db, "whole", (s for s, d in final.items() if d == "ai"))
    temp_table(db, "partly", (s for s, d in final.items() if d in ("delete", "review")))
    return [i for (i,) in db.execute("""
        SELECT id FROM messages
        WHERE sent=0 AND (from_email IN (SELECT value FROM whole)
                          OR (sensitive=1 AND from_email IN (SELECT value FROM partly)))
        ORDER BY date DESC""")]
