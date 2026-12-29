import pytest

from email_cleaner.errors import UserError


def test_suggestions(gmail, run, read_csv):
    run("inventory")
    rows = read_csv()
    assert rows["news@store.example"]["name"] == "Café Store"
    assert rows["friend@mail.example"]["suggestion"] == "keep"
    assert rows["alerts@power.example"]["suggestion"] == "ai"
    # No list headers, but Gmail files it under Updates: still bulk.
    assert rows["info@mail.myinsurer.example"]["suggestion"] == "review"
    assert "me@gmail.com" not in rows


def test_a_few_orders_do_not_save_hundreds_of_ads(gmail, run, read_csv):
    run("inventory")
    store = read_csv()["news@store.example"]
    assert store["suggestion"] == "delete"
    assert "1 with possible invoices" in store["reason"]


def test_summary_sends_sensitive_messages_to_the_ai(gmail, run, capsys):
    run("inventory")
    lines = {line.split()[0]: line.split()[1:3] for line in capsys.readouterr().out.splitlines()
             if line.split()[:1] in (["delete"], ["review"], ["ai"], ["keep"])}
    # store: 599 ads + 1 order; power and the hostile senders go to the AI whole.
    assert lines == {"delete": ["1", "599"], "review": ["1", "120"],
                     "ai": ["3", "241"], "keep": ["1", "120"]}


def test_personal_settings_protect_subdomains(gmail, run, read_csv, tmp_path):
    run("inventory")
    (tmp_path / "settings.toml").write_text(
        'protected_domains = ["myinsurer.example"]', encoding="utf-8-sig")
    run("report")
    assert read_csv()["info@mail.myinsurer.example"]["suggestion"] == "keep"


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp1252"])
def test_keeps_your_decisions(gmail, run, read_csv, tmp_path, encoding):
    run("inventory")
    path = tmp_path / "senders.csv"
    lines = [x + "delete" if x.startswith("news@") else x
             for x in path.read_text("utf-8-sig").splitlines()]
    path.write_bytes("\r\n".join(lines).encode(encoding, "replace"))
    run("report")
    assert read_csv()["news@store.example"]["decision"] == "delete"


def test_a_csv_open_in_excel_leaves_no_temporary_file(gmail, run, tmp_path, monkeypatch):
    run("inventory")

    def locked(source, target):
        raise PermissionError("the file is open in another program")

    monkeypatch.setattr("email_cleaner.inventory.report.os.replace", locked)
    with pytest.raises(UserError, match="Close senders.csv in Excel"):
        run("report")
    assert list(tmp_path.glob("*.tmp")) == []
