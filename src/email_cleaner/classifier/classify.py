"""Labels the doubtful messages with the local model, one by one. Resumable."""
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from datetime import UTC, datetime
from importlib.resources import files
from string import Template

from ..gmail.messages import clean
from .ollama import BadAnswer, Ollama

CATEGORIES = (
    "invoice_receipt", "order_shipping", "travel_booking", "appointment", "account_security",
    "bank_finance", "government", "work_school", "personal", "newsletter", "promotion",
    "notification", "social", "spam_scam", "other")
ACTIONS = ("keep", "delete")
# The reason comes before the action so the model explains itself before deciding.
SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "reason": {"type": "string"},
        "action": {"type": "string", "enum": list(ACTIONS)},
    },
    "required": ["category", "reason", "action"],
}
# (category, action, reason), in the order of the classifications table.
FALLBACK = ("other", "keep", "the model gave no valid answer, so it is kept")


def load_prompts() -> tuple[str, Template, str]:
    """(system prompt, message template, version). The version changes with any edit."""
    folder = files("email_cleaner.classifier") / "prompts"
    system = folder.joinpath("system.md").read_text(encoding="utf-8")
    message = folder.joinpath("message.md").read_text(encoding="utf-8")
    digest = hashlib.sha256((system + message + json.dumps(SCHEMA)).encode()).hexdigest()
    return system, Template(message), digest[:12]


def neutralize(text: str) -> str:
    """Stop an email from closing the <email> block and writing outside it."""
    return re.sub(r"<\s*/?\s*email\b[^>]*>?", "", text or "", flags=re.I)


def validate(answer: dict) -> tuple[str, str, str]:
    category, action = answer.get("category"), answer.get("action")
    if category not in CATEGORIES or action not in ACTIONS:
        raise BadAnswer
    return category, action, clean(str(answer.get("reason", "")))[:200]


VERIFIED = {
    "verified": "yes, Gmail authenticated the sender's domain ({domain})",
    "failed": "no, Gmail's authentication checks failed: the sender may be forged",
    "unverified": "not proven: the sender's domain did not pass Gmail's checks",
    "unknown": "unknown: Gmail recorded no checks (common in old messages)",
}
GMAIL_CATEGORY = {None: "Primary", "promotions": "Promotions", "social": "Social",
                  "updates": "Updates", "forums": "Forums"}


def history(db: sqlite3.Connection, sender: str) -> str:
    """What the reader's own mailbox says about this sender."""
    total, unread = db.execute("SELECT COUNT(*), COALESCE(SUM(unread), 0) FROM messages "
                               "WHERE from_email=? AND sent=0", (sender,)).fetchone()
    written = db.execute("SELECT 1 FROM recipients WHERE email=? LIMIT 1", (sender,)).fetchone()
    return (f"{total} messages from this sender in the mailbox, the reader opened "
            f"{total - unread} of them, and has {'written to' if written else 'never written to'}"
            " this sender")


def prompt_for(db: sqlite3.Connection, message_id: str, template: Template,
               today: str, histories: dict[str, str]) -> str | None:
    """The message filled into the template, or None if it is no longer in the mailbox."""
    row = db.execute("""
        SELECT m.from_email, m.from_name, m.date, m.subject, m.snippet, m.category,
               b.text, a.result
        FROM messages m LEFT JOIN bodies b ON b.id = m.id
                        LEFT JOIN authentication a ON a.id = m.id
        WHERE m.id=?""", (message_id,)).fetchone()
    if row is None:
        return None
    sender, name, date, subject, snippet, category, body, checked = row
    if sender not in histories:
        histories[sender] = history(db, sender)
    return template.substitute(
        today=today, sender=neutralize(sender), name=neutralize(name),
        verified=VERIFIED.get(checked, VERIFIED["unknown"]).format(
            domain=sender.rpartition("@")[2]),
        category=GMAIL_CATEGORY.get(category, "Primary"), history=histories[sender],
        date=(date or "unknown")[:10], subject=neutralize(subject),
        body=neutralize(body or snippet or "(no text)"))


def classify(db: sqlite3.Connection, ollama: Ollama, ids: list[str],
             limit: int | None = None) -> Counter:
    """Classify the messages in ids that have no answer from this model and prompt yet."""
    system, template, version = load_prompts()
    done = {i for (i,) in db.execute(
        "SELECT id FROM classifications WHERE model=? AND prompt=?", (ollama.model, version))}
    pending = [i for i in ids if i not in done][:limit]
    print(f"{len(pending):,} messages to classify with {ollama.model} "
          f"({len(done & set(ids)):,} already classified).", flush=True)
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    histories: dict[str, str] = {}
    actions: Counter = Counter()
    start = time.monotonic()
    for n, message_id in enumerate(pending, 1):
        prompt = prompt_for(db, message_id, template, today, histories)
        if prompt is None:  # trashed or gone since the pool was computed
            continue
        result = FALLBACK
        for _ in range(2):  # one retry: an invalid answer is rare with a JSON schema
            try:
                result = validate(ollama.chat(system, prompt, SCHEMA))
                break
            except BadAnswer:
                continue
        db.execute("INSERT OR REPLACE INTO classifications VALUES (?,?,?,?,?,?,?)",
                   (message_id, *result, ollama.model, version,
                    datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")))
        db.commit()  # after every message: Ctrl+C loses at most one answer
        actions[result[1]] += 1
        remaining = (time.monotonic() - start) / n * (len(pending) - n)
        print(f"\r  {n:,}/{len(pending):,}  ~{remaining / 60:.0f} min left   ",
              end="", flush=True)
    if pending:
        print()
    return actions
