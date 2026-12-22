import pytest

from email_cleaner.errors import UserError
from email_cleaner.gmail import auth

# Store messages are kinds 0-4; number 2 is an order and must survive.
STORE = {n for n in range(1, 1201) if n % 10 < 5} - {2}


@pytest.fixture
def answer(monkeypatch):
    def _answer(text):
        monkeypatch.setattr("builtins.input", lambda prompt: text)
    return _answer


def set_decisions(tmp_path, decisions):
    path = tmp_path / "senders.csv"
    lines = [line + decisions.get(line.split(";")[0], "")
             for line in path.read_text("utf-8-sig").splitlines()]
    path.write_text("\r\n".join(lines), encoding="utf-8-sig")


def test_dry_run_changes_nothing(gmail, run, capsys):
    run("inventory")
    run("trash", "--dry-run")
    assert "599 messages from 1 senders" in capsys.readouterr().out
    assert gmail.modifications == []


def test_trashes_delete_senders_but_not_their_orders(gmail, run, query, answer):
    gmail.total = 3000
    run("inventory")
    answer("trash")
    run("trash")
    store = {n for n in range(1, 3001) if n % 10 < 5} - {2}
    assert gmail.trashed == store
    assert gmail.scopes == [auth.MODIFY]
    assert [len(m["ids"]) for m in gmail.modifications] == [1000, 499]
    assert all(m["addLabelIds"] == ["TRASH"] for m in gmail.modifications)
    assert query("SELECT COUNT(*) FROM trash_log")[0][0] == 1499
    assert query("SELECT id FROM messages WHERE from_email='news@store.example'") == [
        (f"{2:016x}",)]


def test_nothing_happens_without_typing_trash(gmail, run, answer):
    run("inventory")
    answer("yes")
    run("trash")
    assert gmail.trashed == set()
    assert gmail.scopes == [auth.READONLY]  # it did not even sign in again


def test_your_decisions_win_over_suggestions(gmail, run, answer, tmp_path):
    run("inventory")
    set_decisions(tmp_path, {"news@store.example": "keep",
                             "info@mail.myinsurer.example": "Delete"})
    answer("trash")
    run("trash")
    assert gmail.trashed == {n for n in range(1, 1201) if n % 10 == 8}


def test_unknown_decisions_stop_everything(gmail, run, answer, tmp_path):
    run("inventory")
    set_decisions(tmp_path, {"news@store.example": "borrar"})
    answer("trash")
    with pytest.raises(UserError, match="borrar"):
        run("trash")
    assert gmail.trashed == set()


def test_refuses_a_partial_inventory(gmail, run, answer):
    run("inventory", "--limit", "700")
    answer("trash")
    with pytest.raises(UserError, match="partial"):
        run("trash")


def test_refuses_another_account(gmail, run, answer):
    run("inventory")
    gmail.account = "other@gmail.com"
    answer("trash")
    with pytest.raises(UserError, match="belongs to me@gmail.com"):
        run("trash")
    assert gmail.trashed == set()


def test_restore_brings_the_last_run_back(gmail, run, query, answer):
    run("inventory")
    answer("trash")
    run("trash")
    assert gmail.trashed == STORE
    run("restore")
    assert gmail.trashed == set()
    assert query("SELECT SUM(restored) FROM trash_log")[0][0] == len(STORE)
    with pytest.raises(UserError, match="nothing to restore"):
        run("restore")
    run("inventory")
    assert query("SELECT COUNT(*) FROM messages")[0][0] == 1200
