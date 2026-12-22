import csv
import sqlite3

import pytest
from fake_gmail import FakeGmail
from fake_ollama import FakeOllama

from email_cleaner import cli
from email_cleaner.classifier.ollama import Ollama
from email_cleaner.gmail.client import Gmail


class FakeCredentials:
    def __init__(self):
        self.refreshes = 0

    def token(self):
        return "fake-token"

    def refresh(self):
        self.refreshes += 1


class FakeClock:
    """Waiting is instant: it only moves this clock forward."""

    def __init__(self):
        self.now = 0.0
        self.waits = []

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def gmail(monkeypatch):
    fake = FakeGmail(total=1200)
    fake.scopes, fake.clock = [], FakeClock()

    def connect(client_file, scopes):
        fake.scopes = scopes
        # No throttling here: the rate limiter has its own tests.
        return Gmail(FakeCredentials(), transport=fake.transport(),
                     units_per_minute=10**12, wait=fake.clock.wait, clock=fake.clock)

    monkeypatch.setattr(cli, "connect", connect)
    return fake


@pytest.fixture
def ollama(monkeypatch):
    fake = FakeOllama()
    monkeypatch.setattr(cli, "Ollama", lambda model: Ollama(model, transport=fake.transport()))
    return fake


@pytest.fixture
def run(tmp_path):
    def _run(command, *extra):
        cli.run([command, "--data", str(tmp_path), *extra])
    return _run


@pytest.fixture
def query(tmp_path):
    def _query(sql):
        db = sqlite3.connect(tmp_path / "mail.db")
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()
    return _query


@pytest.fixture
def read_csv(tmp_path):
    def _read_csv():
        with open(tmp_path / "senders.csv", encoding="utf-8-sig", newline="") as f:
            return {r["sender"]: r for r in csv.DictReader(f, delimiter=";")}
    return _read_csv
