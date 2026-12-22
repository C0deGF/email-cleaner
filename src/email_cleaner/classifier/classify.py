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
    actions: Counter = Counter()
    start = time.monotonic()
    for n, message_id in enumerate(pending, 1):
        row = db.execute("""
            SELECT m.from_email, m.from_name, m.date, m.subject, m.snippet, b.text
            FROM messages m LEFT JOIN bodies b ON b.id = m.id WHERE m.id=?""",
                         (message_id,)).fetchone()
        if row is None:  # trashed or gone since the pool was computed
            continue
        sender, name, date, subject, snippet, body = row
        prompt = template.substitute(
            today=today, sender=neutralize(sender), name=neutralize(name),
            date=(date or "unknown")[:10], subject=neutralize(subject),
            body=neutralize(body or snippet or "(no text)"))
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
