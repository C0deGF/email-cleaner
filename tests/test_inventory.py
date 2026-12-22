import sqlite3

import pytest

from email_cleaner import cli
from email_cleaner.errors import UserError
from email_cleaner.gmail import auth


def count(query):
    return query("SELECT COUNT(*) FROM messages")[0][0]


def test_only_reads(gmail, run):
    run("inventory")
    assert gmail.scopes == [auth.READONLY]
    assert {r.method for r in gmail.requests} == {"GET"}


def test_resumes_after_limit(gmail, run, query, capsys):
    run("inventory", "--limit", "700")
    assert count(query) == 700
    assert query("SELECT MIN(id) FROM messages")[0][0] == f"{501:016x}"  # the newest ones
    assert "PARTIAL" in capsys.readouterr().out
    run("inventory")
    assert count(query) == 1200


def test_retries_rate_limits_and_server_errors(gmail, run, query):
    gmail.pending_errors = [429, 503, 500]
    run("inventory")
    assert count(query) == 1200


def test_waits_out_the_per_minute_quota(gmail, run, query):
    quota = (403, {"error": {
        "message": "Quota exceeded for quota metric 'Total Query Cost' and limit "
                   "'Units per minute per user'",
        "errors": [{"reason": "rateLimitExceeded"}]}})
    gmail.pending_errors = [quota] * 3
    run("inventory")
    assert count(query) == 1200
    assert gmail.clock.now >= 1 + 2 + 4  # backed off longer after each rejection


def test_gives_up_on_permanent_errors(gmail, run):
    gmail.pending_errors = [403]
    with pytest.raises(UserError, match="403"):
        run("inventory")


def test_forgets_what_is_no_longer_in_gmail(gmail, run, query):
    run("inventory")
    gmail.total = 1100
    run("inventory")
    assert count(query) == 1100


def test_flags(gmail, run, query):
    run("inventory")
    assert query("SELECT SUM(unread), SUM(category='promotions') FROM messages")[0] == (576, 600)


def test_hostile_content_is_neutralized(gmail, run, query, read_csv):
    run("inventory")
    assert read_csv()["'=evil@hostile.example"]["name"] == "'=cmd|calc"
    subject, snippet, date = query(
        f"SELECT subject, snippet, date FROM messages WHERE id='{29:016x}'")[0]
    assert "\x1b" not in subject
    assert snippet == "Click <here>[2J now"
    assert date == "2020-01-01T00:30:00Z"


def test_does_not_mix_accounts(gmail, run):
    run("inventory")
    gmail.account = "other@gmail.com"
    with pytest.raises(UserError, match="me@gmail.com"):
        run("inventory")


def test_explains_how_to_get_the_client_file(tmp_path):
    with pytest.raises(UserError, match="Desktop app"):
        cli.run(["inventory", "--data", str(tmp_path)])


def test_rejects_databases_from_other_versions(tmp_path):
    sqlite3.connect(tmp_path / "mail.db").execute("CREATE TABLE messages (uid INTEGER)")
    with pytest.raises(UserError, match="Delete it"):
        cli.run(["report", "--data", str(tmp_path)])


def test_rejects_cloud_synced_folders(tmp_path):
    with pytest.raises(UserError, match="cloud"):
        cli.run(["report", "--data", str(tmp_path / "OneDrive" / "data")])
