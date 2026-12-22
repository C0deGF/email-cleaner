"""Sign in with Google (OAuth 2.0 for desktop apps: loopback redirect + PKCE).

Tokens only live in memory: nothing is written to disk, so every run asks you to sign in.
"""
import base64
import hashlib
import json
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..errors import UserError

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
READONLY = "https://www.googleapis.com/auth/gmail.readonly"
# Read, label and trash, but not delete permanently. Only for the trash and restore commands.
MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SIGN_IN_TIMEOUT = 300

SETUP_HELP = """\
Missing the Google OAuth client file: {path}
Create it once (free):
  1. https://console.cloud.google.com/ > create a project
  2. Enable the Gmail API for that project
  3. Google Auth Platform > Audience: External, Testing, add your Gmail address as a test user
  4. Google Auth Platform > Clients > Create client > Desktop app > download the JSON
  5. Save it as {path}
The README has the detailed steps."""


@dataclass(frozen=True)
class Client:
    client_id: str
    client_secret: str


def load_client(path: Path) -> Client:
    """Read the client JSON downloaded from Google Cloud (Desktop app type)."""
    if not path.exists():
        raise UserError(SETUP_HELP.format(path=path))
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise UserError(f"Cannot parse {path}: {e}") from None
    installed = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(installed, dict):
        raise UserError(f"{path} is not a Desktop app client. Create one of type 'Desktop app'.")
    try:
        return Client(installed["client_id"], installed["client_secret"])
    except KeyError as e:
        raise UserError(f"{path} has no {e}. Download it again from Google Cloud.") from None


@dataclass
class Credentials:
    """Access token that refreshes itself. Safe to share between threads."""
    client: Client
    http: httpx.Client
    access_token: str
    refresh_token: str | None
    expires_at: float
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def token(self) -> str:
        with self._lock:
            if time.monotonic() > self.expires_at - 60:
                self._refresh()
            return self.access_token

    def refresh(self) -> None:
        with self._lock:
            self._refresh()

    def _refresh(self) -> None:
        if not self.refresh_token:
            raise UserError("The Google session expired. Run again to sign in.")
        data = _token_request(self.http, {
            "grant_type": "refresh_token", "refresh_token": self.refresh_token,
            "client_id": self.client.client_id, "client_secret": self.client.client_secret})
        self.access_token = data["access_token"]
        self.expires_at = time.monotonic() + int(data.get("expires_in", 3600))


def _token_request(http: httpx.Client, form: dict[str, str]) -> dict:
    response = http.post(TOKEN_URI, data=form)
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code != 200 or "access_token" not in data:
        reason = data.get("error_description") or data.get("error") or response.status_code
        raise UserError(f"Google refused the sign-in: {reason}")
    return data


class _Redirect(BaseHTTPRequestHandler):
    """Receives Google's redirect on 127.0.0.1 and keeps its query parameters."""

    def do_GET(self):
        query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        if "code" not in query and "error" not in query:
            self.send_response(404)
            self.end_headers()
            return
        self.server.result = query
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<p>email-cleaner: sign-in received. You can close this tab.</p>")

    def log_message(self, *args):
        pass


def authorize(client: Client, scopes: list[str], http: httpx.Client) -> Credentials:
    """Open the browser to sign in with Google and return the granted credentials."""
    server = HTTPServer(("127.0.0.1", 0), _Redirect)
    server.result = None
    server.timeout = 1
    redirect_uri = f"http://127.0.0.1:{server.server_port}"
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = AUTH_URI + "?" + urlencode({
        "client_id": client.client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(scopes), "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent"})

    print(f"Opening your browser to sign in with Google. If it does not open, visit:\n{url}\n",
          flush=True)
    webbrowser.open(url)
    deadline = time.monotonic() + SIGN_IN_TIMEOUT
    try:
        while server.result is None:
            if time.monotonic() > deadline:
                raise UserError("Timed out waiting for the Google sign-in.")
            server.handle_request()
    finally:
        server.server_close()

    result = server.result
    if result.get("state") != state:
        raise UserError("The sign-in response does not match this request. Run again.")
    if "error" in result:
        raise UserError(f"Sign-in cancelled or denied: {result['error']}")
    data = _token_request(http, {
        "grant_type": "authorization_code", "code": result["code"],
        "redirect_uri": redirect_uri, "code_verifier": verifier,
        "client_id": client.client_id, "client_secret": client.client_secret})
    # Google lets you untick permissions on the consent screen.
    missing = set(scopes) - set(data.get("scope", "").split())
    if missing:
        raise UserError("You did not grant the permission email-cleaner needs: "
                        f"{', '.join(sorted(missing))}. Run again and tick it.")
    return Credentials(client, http, data["access_token"], data.get("refresh_token"),
                       time.monotonic() + int(data.get("expires_in", 3600)))
