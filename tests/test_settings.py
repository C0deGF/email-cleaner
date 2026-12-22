import pytest

from email_cleaner import cli
from email_cleaner.errors import UserError


@pytest.mark.parametrize("text", [
    "protected_domains = [", 'protected_domain = ["a.com"]',
    'protected_domains = "a.com"', "bulk_threshold = 80",
])
def test_wrong_settings_do_not_pass_silently(tmp_path, text):
    (tmp_path / "settings.toml").write_text(text, encoding="utf-8")
    with pytest.raises(UserError):
        cli.run(["report", "--data", str(tmp_path)])
