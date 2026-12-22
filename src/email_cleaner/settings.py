"""Personal settings. They live in the data folder, never in the repository."""
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import UserError

# Common Spanish government agencies and banks. Your own go in settings.toml.
COMMON_DOMAINS = frozenset({
    "gob.es", "agenciatributaria.es", "seg-social.es", "dgt.es", "correos.es",
    "bancosantander.es", "gruposantander.es", "bbva.es", "bbva.com",
    "caixabank.com", "caixabank.es", "bancsabadell.com", "bankinter.com",
    "ing.es", "ing.com", "unicajabanco.es", "kutxabank.es", "abanca.com",
    "ibercaja.es", "openbank.es", "revolut.com", "n26.com", "paypal.com", "paypal.es",
})

TEMPLATE = """\
# Personal settings for email-cleaner. Do not commit it: it reveals who you deal with.

# Senders never suggested for deletion, on top of the built-in ones.
# A domain covers all its subdomains. Example: ["mycompany.com", "myinsurer.es"]
protected_domains = []

# Share of bulk messages needed to treat a sender as bulk (0 to 1).
bulk_threshold = 0.8

# Share of unread messages needed to suggest "delete" (0 to 1).
unread_threshold = 0.8
"""


@dataclass(frozen=True)
class Settings:
    domains: frozenset[str] = COMMON_DOMAINS
    bulk_threshold: float = 0.8
    unread_threshold: float = 0.8

    def protects(self, domain: str) -> bool:
        return any(domain == d or domain.endswith("." + d) for d in self.domains)


def load(path: Path) -> Settings:
    """Read settings.toml, creating it with default values if it does not exist."""
    if not path.exists():
        path.write_text(TEMPLATE, encoding="utf-8")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise UserError(f"Cannot parse {path}: {e}") from None

    # A misspelled key would leave a domain unprotected without anyone noticing.
    unknown = set(data) - {"protected_domains", "bulk_threshold", "unread_threshold"}
    if unknown:
        raise UserError(f"Unknown settings in {path}: {', '.join(sorted(unknown))}")
    domains = data.get("protected_domains", [])
    if not isinstance(domains, list) or not all(
            isinstance(d, str) and d.strip() for d in domains):
        raise UserError(f"protected_domains must be a list of strings in {path}")
    thresholds = {}
    for key in ("bulk_threshold", "unread_threshold"):
        value = data.get(key, 0.8)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise UserError(f"{key} must be a number between 0 and 1 in {path}")
        thresholds[key] = value
    own = {d.strip().lower().rpartition("@")[2] for d in domains}
    return Settings(domains=COMMON_DOMAINS | own, **thresholds)
