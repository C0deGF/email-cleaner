"""Turns Gmail API messages into rows. Everything that comes in here is untrusted content."""
import base64
import binascii
import email.header
import email.utils
import html
import json
import re
import unicodedata
from datetime import UTC, datetime
from html.parser import HTMLParser

# If the subject matches, the sender is not deleted in bulk: its messages go one by one
# to the AI. Spanish and English keywords, because the mailbox mixes both.
SENSITIVE_SUBJECT = re.compile(
    r"factura|recibo|justificante|n[oó]mina|contrato|p[oó]liza|garant[ií]a|"
    r"\bpedido\b|\breserva|billete|tarjeta de embarque|\bcita\b|certificad|"
    r"vencimiento|impuesto|matr[ií]cula|contrase[nñ]a|"
    r"invoice|receipt|\border\b|booking|reservation|itinerary|boarding|"
    r"contract|warranty|payslip|statement|password",
    re.I,
)

HEADERS = ["From", "To", "Cc", "Subject", "List-Unsubscribe", "List-Id", "Precedence"]
# Only what to_row reads, to keep responses small.
FIELDS = "id,threadId,labelIds,snippet,sizeEstimate,internalDate,payload/headers"
# The body for the AI: the MIME tree with the text parts (format=full).
BODY_FIELDS = "id,payload"
# Enough for the model to tell what a message is about, and it fits num_ctx comfortably.
BODY_LIMIT = 2000

MessageRow = tuple
RecipientRow = tuple[str, str]


def clean(text: str) -> str:
    """Strip control and invisible characters: the content of an email cannot be trusted."""
    no_control = "".join(
        " " if c in "\r\n\t" else c for c in text
        if c in "\r\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
    return " ".join(no_control.split())


def decode(value: object) -> str:
    """Decode RFC 2047 encoded words (=?utf-8?Q?...?=), which Gmail returns as is."""
    if not value:
        return ""
    parts = []
    try:
        chunks = email.header.decode_header(str(value))
    except Exception:
        return clean(str(value))
    for chunk, charset in chunks:
        if isinstance(chunk, bytes):
            for attempt in (charset if charset != "unknown-8bit" else None, "utf-8", "latin-1"):
                if not attempt:
                    continue
                try:
                    chunk = chunk.decode(attempt)
                    break
                except (LookupError, UnicodeError):
                    continue
        parts.append(chunk)
    return clean("".join(parts))


def addresses(values: list[str]) -> list[tuple[str, str]]:
    return [(decode(n), clean(a).lower())
            for n, a in email.utils.getaddresses(values) if "@" in a]


def iso_date(internal: object) -> str | None:
    """Gmail's internalDate (milliseconds since 1970) -> ISO in UTC."""
    try:
        moment = datetime.fromtimestamp(int(internal) / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def to_row(message: dict) -> tuple[MessageRow, list[RecipientRow]]:
    headers: dict[str, list[str]] = {}
    for h in message.get("payload", {}).get("headers", []):
        headers.setdefault(str(h.get("name", "")).lower(), []).append(str(h.get("value", "")))

    def first(name):
        return headers.get(name, [""])[0]

    labels = message.get("labelIds", [])
    name, sender = (addresses(headers.get("from", [])) or [("", "(no sender)")])[0]
    subject = decode(first("subject"))
    # List-Id counts as bulk here; mailing lists you take part in stay
    # protected anyway because you have written to them.
    bulk = bool(first("list-unsubscribe") or first("list-id")
                or first("precedence").strip().lower() in ("bulk", "list", "junk"))
    sent = "SENT" in labels
    row = (message["id"], message.get("threadId"), iso_date(message.get("internalDate")),
           int(message.get("sizeEstimate") or 0), sender, name, sender.rpartition("@")[2],
           subject, clean(html.unescape(message.get("snippet", ""))), int(bulk),
           int(bool(SENSITIVE_SUBJECT.search(subject))), clean(first("list-unsubscribe")),
           json.dumps(labels, ensure_ascii=False), int(sent))
    recipients = {a for _, a in addresses(headers.get("to", []) + headers.get("cc", []))}
    return row, [(message["id"], a) for a in recipients] if sent else []


class _HTMLText(HTMLParser):
    """Visible text of an HTML body: no tags, scripts, styles or head."""

    HIDDEN = {"script", "style", "head", "title", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden += 1
        self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.HIDDEN and self.hidden:
            self.hidden -= 1
        self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _part_text(part: dict) -> str:
    data = part.get("body", {}).get("data")
    if not data:
        return ""
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return ""
    content_type = next((str(h.get("value", "")) for h in part.get("headers", [])
                         if str(h.get("name", "")).lower() == "content-type"), "")
    charset = re.search(r'charset="?([\w.:-]+)', content_type, re.I)
    try:
        return raw.decode(charset.group(1) if charset else "utf-8", "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def _text_parts(part: dict, found: dict[str, list[str]]) -> None:
    """Collect text/plain and text/html parts, depth first, skipping attachments."""
    mime = str(part.get("mimeType", "")).lower()
    if part.get("filename"):
        return
    if mime in ("text/plain", "text/html"):
        found[mime].append(_part_text(part))
    for child in part.get("parts", []) or []:
        _text_parts(child, found)


def body_text(message: dict, limit: int = BODY_LIMIT) -> str:
    """Readable text of a format=full message, cleaned and cut to limit characters.

    Prefers the plain-text version; falls back to the HTML one without tags.
    Links become [link]: they are long, say little, and could carry tracking tokens.
    """
    found: dict[str, list[str]] = {"text/plain": [], "text/html": []}
    _text_parts(message.get("payload", {}), found)
    text = " ".join(t for t in found["text/plain"] if t.strip())
    if not text:
        parser = _HTMLText()
        for chunk in found["text/html"]:
            parser.feed(chunk)
        text = "".join(parser.parts)
    text = re.sub(r"https?://\S+|www\.\S+", "[link]", html.unescape(text))
    return clean(text)[:limit]
