"""Command line."""
import argparse
import logging
import os
import re
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

import httpx

from . import __version__, database, settings
from .classifier.classify import classify
from .classifier.ollama import MODEL, Ollama
from .classifier.review import write_messages
from .cleanup import trash
from .errors import UserError
from .gmail import auth
from .gmail.client import Gmail
from .inventory.decisions import ai_pool
from .inventory.report import write_report
from .inventory.sync import download, download_bodies


def prepare_data_dir(path: Path) -> Path:
    folder = path.expanduser().resolve()
    if re.search(r"onedrive|dropbox|google ?drive|icloud|mobile documents", str(folder), re.I):
        raise UserError(f"{folder} seems to be synced to the cloud. Pick another one with --data.")
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        folder.chmod(0o700)
    return folder


def connect(client_file: Path, scopes: list[str]) -> Gmail:
    """Sign in with Google in the browser and return a Gmail API client."""
    client = auth.load_client(client_file)
    credentials = auth.authorize(client, scopes, httpx.Client(timeout=30))
    return Gmail(credentials)


def confirm(prompt: str, word: str) -> bool:
    try:
        return input(prompt).strip().lower() == word
    except EOFError:
        return False


def write_reports(db: sqlite3.Connection, folder: Path, preferences: settings.Settings) -> None:
    """senders.csv first: its decisions say which messages go into messages.csv."""
    write_report(db, folder / "senders.csv", preferences)
    write_messages(db, folder / "messages.csv", ai_pool(db, folder / "senders.csv", preferences))


def classify_command(db: sqlite3.Connection, folder: Path, preferences: settings.Settings,
                     a: argparse.Namespace) -> None:
    ollama = Ollama(a.model)
    try:
        ollama.check()
        classify(db, ollama, ai_pool(db, folder / "senders.csv", preferences), a.limit)
    finally:
        ollama.close()


def trash_command(db: sqlite3.Connection, folder: Path, preferences: settings.Settings,
                  a: argparse.Namespace) -> None:
    planned = trash.plan(db, folder / "senders.csv", folder / "messages.csv", preferences)
    if not planned:
        print("Nothing to move to the Trash: nothing is marked 'delete'.")
        return
    trash.show(planned, database.get_meta(db, "synced_at"))
    if a.dry_run:
        return
    if not confirm('\nType "trash" to move them to the Trash: ', "trash"):
        print("Nothing done.")
        return
    gmail = connect(a.client or folder / "client_secret.json", [auth.MODIFY])
    try:
        run_id = trash.execute(db, gmail, planned)
    finally:
        gmail.close()
    print(f"\nDone. Gmail deletes them for good after 30 days; until then you can undo it "
          f"with the restore command (run {run_id}).")
    write_reports(db, folder, preferences)


def restore_command(db: sqlite3.Connection, folder: Path, a: argparse.Namespace) -> None:
    gmail = connect(a.client or folder / "client_secret.json", [auth.MODIFY])
    try:
        run_id, count = trash.restore(db, gmail, a.run)
    finally:
        gmail.close()
    print(f"Took {count:,} messages of run {run_id} out of the Trash. Run the inventory to "
          "bring them back into the report.")


def run(arguments: Sequence[str] | None = None) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", type=Path, default=Path.home() / "email-cleaner-data",
                        help="local data folder (default: %(default)s)")
    online = argparse.ArgumentParser(add_help=False)
    online.add_argument("--client", type=Path,
                        help="Google OAuth client JSON (default: client_secret.json in --data)")
    p = argparse.ArgumentParser(prog="email-cleaner", description="Gmail cleanup, locally.")
    p.add_argument("--version", action="version", version=__version__)
    commands = p.add_subparsers(dest="command", required=True)
    inv = commands.add_parser("inventory", parents=[common, online],
                              help="read the Gmail headers (read-only) and build the CSV")
    inv.add_argument("--limit", type=int, help="only inventory the N most recent messages")
    commands.add_parser("report", parents=[common], help="rebuild the CSVs without connecting")
    cl = commands.add_parser("classify", parents=[common],
                             help="label the doubtful messages with the local model (Ollama)")
    cl.add_argument("--limit", type=int, help="only classify N messages, e.g. to try it out")
    cl.add_argument("--model", default=MODEL, help="Ollama model (default: %(default)s)")
    tr = commands.add_parser("trash", parents=[common, online],
                             help="move what is marked 'delete' to the Gmail Trash")
    tr.add_argument("--dry-run", action="store_true", help="only show what would be moved")
    rs = commands.add_parser("restore", parents=[common, online],
                             help="take the last trash run back out of the Trash")
    rs.add_argument("--run", help="restore this run instead of the last one")
    a = p.parse_args(arguments)

    folder = prepare_data_dir(a.data)
    preferences = settings.load(folder / "settings.toml")
    db = database.connect(folder / "mail.db")
    try:
        if a.command == "trash":
            return trash_command(db, folder, preferences, a)
        if a.command == "restore":
            return restore_command(db, folder, a)
        if a.command == "classify":
            classify_command(db, folder, preferences, a)
        if a.command == "inventory":
            gmail = connect(a.client or folder / "client_secret.json", [auth.READONLY])
            try:
                download(db, gmail, a.limit)
                download_bodies(db, gmail, ai_pool(db, folder / "senders.csv", preferences))
            finally:
                gmail.close()
        write_reports(db, folder, preferences)
        print(f"\nFiles in {folder}\n  senders.csv    one row per sender, with a suggestion"
              "\n  messages.csv   one row per message the AI looks at, with its answer"
              "\n  mail.db        SQLite with the headers"
              "\n  settings.toml  your protected domains and thresholds")
    finally:
        db.close()


def main() -> None:
    # Diagnostics go through logging (stderr); results for the user are printed.
    logging.basicConfig(level=logging.WARNING, format="\n%(levelname)s: %(message)s")
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        run()
    except UserError as e:
        sys.exit(f"\nError: {e}")
    except KeyboardInterrupt:
        sys.exit("\nInterrupted. Everything downloaded is saved: run again to resume.")
    except (OSError, httpx.HTTPError) as e:
        sys.exit(f"\nConnection or disk error: {e}")
