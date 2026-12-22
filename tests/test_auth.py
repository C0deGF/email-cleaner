import json
import threading
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from email_cleaner.errors import UserError
from email_cleaner.gmail import auth

CLIENT = auth.Client("id.apps.googleusercontent.com", "not-so-secret")


def fake_browser(monkeypatch, answer):
    """Replace the browser: answer(params) returns what Google sends back to the redirect."""
    seen = {}

    def open_(url):
        params = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen.update(params)
        reply = answer(params)
        threading.Thread(target=httpx.get, args=(params["redirect_uri"],),
                         kwargs={"params": reply}, daemon=True).start()

    monkeypatch.setattr(auth.webbrowser, "open", open_)
    return seen


def token_server(scope=auth.READONLY):
    calls = []

    def handle(request):
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        calls.append(form)
        body = {"access_token": f"access-{len(calls)}", "expires_in": 3600, "scope": scope}
        if form["grant_type"] == "authorization_code":
            body["refresh_token"] = "refresh"
        return httpx.Response(200, json=body)

    return httpx.Client(transport=httpx.MockTransport(handle)), calls


def test_signs_in_with_pkce_and_refreshes(monkeypatch):
    seen = fake_browser(monkeypatch, lambda p: {"code": "the-code", "state": p["state"]})
    http, calls = token_server()
    credentials = auth.authorize(CLIENT, [auth.READONLY], http)
    assert seen["scope"] == auth.READONLY
    assert seen["code_challenge_method"] == "S256"
    assert seen["redirect_uri"].startswith("http://127.0.0.1:")
    assert calls[0]["code"] == "the-code" and calls[0]["code_verifier"]
    assert credentials.token() == "access-1"
    credentials.refresh()
    assert credentials.token() == "access-2"
    assert calls[1] == {"grant_type": "refresh_token", "refresh_token": "refresh",
                        "client_id": CLIENT.client_id, "client_secret": CLIENT.client_secret}


def test_rejects_a_forged_redirect(monkeypatch):
    fake_browser(monkeypatch, lambda p: {"code": "evil", "state": "guessed"})
    http, calls = token_server()
    with pytest.raises(UserError, match="does not match"):
        auth.authorize(CLIENT, [auth.READONLY], http)
    assert calls == []


def test_denied_sign_in(monkeypatch):
    fake_browser(monkeypatch, lambda p: {"error": "access_denied", "state": p["state"]})
    with pytest.raises(UserError, match="access_denied"):
        auth.authorize(CLIENT, [auth.READONLY], token_server()[0])


def test_unticked_permission(monkeypatch):
    fake_browser(monkeypatch, lambda p: {"code": "the-code", "state": p["state"]})
    with pytest.raises(UserError, match="did not grant"):
        auth.authorize(CLIENT, [auth.READONLY], token_server(scope="openid")[0])


@pytest.mark.parametrize("content, message", [
    ({"web": {"client_id": "x"}}, "Desktop app"),
    ({"installed": {"client_id": "x"}}, "client_secret"),
    ("not json", "Cannot parse"),
])
def test_bad_client_files(tmp_path, content, message):
    path = tmp_path / "client_secret.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    with pytest.raises(UserError, match=message):
        auth.load_client(path)


def test_reads_the_file_google_gives_you(tmp_path):
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps({"installed": {
        "client_id": CLIENT.client_id, "client_secret": CLIENT.client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "redirect_uris": ["http://localhost"]}}))
    assert auth.load_client(path) == CLIENT
