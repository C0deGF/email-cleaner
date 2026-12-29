"""Groups by sender and suggests what to do. It does not act on the mailbox."""
import csv
import os
import sqlite3
from pathlib import Path

from ..errors import UserError
from ..settings import Settings


def suggest(r: sqlite3.Row, settings: Settings) -> tuple[str, str]:
    """Return (suggestion, reason). It is only a proposal: nothing is executed here.

    For "delete" and "review" the suggestion covers the sender's ordinary messages:
    the ones with a sensitive subject always go to the AI one by one (see ai_messages).
    """
    if r["contacted"]:
        return "keep", "you have written to them"
    if r["starred"]:
        return "keep", "has starred messages"
    if settings.protects(r["domain"]):
        return "keep", "protected domain"
    if r["sensitive"] == r["total"]:
        return "ai", "every subject looks like an invoice, order or appointment"
    if r["bulk"] / r["total"] < settings.bulk_threshold:
        return "ai", "does not look like bulk mail"
    if r["unread"] / r["total"] >= settings.unread_threshold:
        return "delete", "bulk and you almost never open it"
    return "review", "bulk, but you open it sometimes"


def ai_messages(r: sqlite3.Row, suggestion: str) -> tuple[int, int]:
    """(messages, bytes) of this sender that go to the AI one by one."""
    if suggestion == "ai":
        return r["total"], r["bytes"]
    if suggestion == "keep":
        return 0, 0
    return r["sensitive"], r["sensitive_bytes"]


# Bulk: list headers, or anything Gmail keeps out of Primary (promotions, social,
# updates, forums). People you write to stay protected by the "keep" rules.
QUERY = """
WITH own AS (SELECT DISTINCT from_email FROM messages WHERE sent=1),
     contacts AS (SELECT DISTINCT email FROM recipients)
SELECT m.from_email AS sender, MAX(m.from_name) AS name, m.domain AS domain,
       COUNT(*) AS total, SUM(m.bytes) AS bytes, SUM(m.unread) AS unread,
       SUM(m.bulk OR m.category IS NOT NULL) AS bulk,
       SUM(m.sensitive) AS sensitive, SUM(m.sensitive * m.bytes) AS sensitive_bytes,
       SUM(m.starred) AS starred,
       MIN(m.date) AS first_date, MAX(m.date) AS last_date,
       m.from_email IN (SELECT email FROM contacts) AS contacted
FROM messages m
WHERE m.sent=0 AND m.from_email NOT IN (SELECT from_email FROM own)
GROUP BY m.from_email ORDER BY total DESC, bytes DESC
"""

COLUMNS = ["sender", "name", "domain", "messages", "MB", "unread_pct", "bulk_pct",
           "sensitive_subjects", "first", "last", "suggestion", "reason",
           "examples", "decision"]


def cell(value: object) -> object:
    """Stop Excel from running sender-written text as a formula."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


def write_csv(path: Path, columns: list[str], rows: list[list]) -> None:
    """Write for Spanish-locale Excel (";" and a BOM), replacing the old file in one step."""
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(columns)
        w.writerows([cell(v) for v in row] for row in rows)
    try:
        os.replace(temporary, path)
    except PermissionError:
        # Excel locks the files it has open; do not leave the new version lying around.
        temporary.unlink(missing_ok=True)
        raise UserError(f"Close {path.name} in Excel and run: email-cleaner report") from None


def previous_decisions(path: Path, key: str = "sender") -> dict[str, str]:
    """Keep whatever you already wrote in the 'decision' column, by the key column."""
    if not path.exists():
        return {}
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", "replace")
    lines = text.splitlines()
    if not lines:
        return {}
    delimiter = max(";,\t", key=lines[0].count)
    reader = csv.DictReader(lines, delimiter=delimiter)
    return {f[key].lstrip("'"): f["decision"].strip()
            for f in reader if f.get(key) and (f.get("decision") or "").strip()}


def write_report(db: sqlite3.Connection, path: Path, settings: Settings) -> None:
    db.row_factory = sqlite3.Row
    senders = db.execute(QUERY).fetchall()
    if not senders:
        raise UserError("There are no messages in the inventory yet.")

    examples = {}
    for r in db.execute("""
            SELECT from_email, subject FROM (
                SELECT from_email, subject,
                       ROW_NUMBER() OVER (PARTITION BY from_email ORDER BY date DESC) AS n
                FROM messages) WHERE n<=3"""):
        examples.setdefault(r["from_email"], []).append(r["subject"][:80])

    previous = previous_decisions(path)
    # Per suggestion: [senders, messages, bytes]. A sender's sensitive messages count as "ai".
    by_suggestion = {name: [0, 0, 0] for name in ("delete", "review", "ai", "keep")}
    rows = []
    for r in senders:
        suggestion, reason = suggest(r, settings)
        to_ai, ai_bytes = ai_messages(r, suggestion)
        if to_ai and suggestion != "ai":
            reason += f"; {to_ai} with possible invoices, orders or appointments go to the AI"
        tally = by_suggestion[suggestion]
        tally[0] += 1
        tally[1] += r["total"] - to_ai
        tally[2] += r["bytes"] - ai_bytes
        by_suggestion["ai"][1] += to_ai
        by_suggestion["ai"][2] += ai_bytes
        rows.append([
            r["sender"], r["name"], r["domain"], r["total"],
            # Decimal comma and ";" delimiter: the CSV targets Excel with a Spanish locale.
            f"{r['bytes'] / 1e6:.1f}".replace(".", ","),
            round(100 * r["unread"] / r["total"]), round(100 * r["bulk"] / r["total"]),
            r["sensitive"], (r["first_date"] or "")[:10], (r["last_date"] or "")[:10],
            suggestion, reason, " | ".join(examples.get(r["sender"], [])),
            previous.get(r["sender"], "")])

    write_csv(path, COLUMNS, rows)

    total = sum(s[1] for s in by_suggestion.values())
    print(f"\n{total:,} messages received from {len(rows):,} senders\n")
    print(f"{'Suggestion':<12}{'Senders':>11}{'Messages':>10}{'%':>6}{'MB':>9}")
    for name, (n, messages, size) in by_suggestion.items():
        print(f"{name:<12}{n:>11,}{messages:>10,}{100 * messages / total:>6.0f}{size / 1e6:>9,.0f}")
    print("\nSenders with the most messages:")
    for f in rows[:15]:
        print(f"  {f[3]:>6,}  {f[5]:>3}% unread  {f[10]:<10} {f[0][:55]}")
