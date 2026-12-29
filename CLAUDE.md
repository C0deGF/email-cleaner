# Project: email-cleaner

## What it does
Cleans up a Gmail mailbox locally: reads headers through the Gmail API (OAuth, read-only),
suggests what to do with each sender, classifies the doubtful messages one by one with a local
model through Ollama, and moves what is approved to the Trash.

## Commands
- Install: `uv sync`
- Run: `uv run email-cleaner --help` (or `uv run python -m email_cleaner`)
- Tests: `uv run pytest`
- Single test file: `uv run pytest tests/test_report.py`
- Lint: `uv run ruff check .`
- Add a dependency: `uv add <pkg>` (dev: `uv add --dev <pkg>`). Never edit `uv.lock` by hand.

## Layout
- `src/email_cleaner/gmail/` — Gmail API access: `auth.py` (OAuth), `client.py`, `messages.py`.
  Every command uses the `gmail.readonly` scope except `trash` and `restore`, which ask for
  `gmail.modify` (can trash, cannot delete permanently). Never request `mail.google.com`.
- `src/email_cleaner/cleanup/trash.py` — stage 4, the only code that changes the mailbox, and
  only by adding/removing the TRASH label. It logs before acting; keep it that way.
- Never run `inventory`, `trash` or `restore` yourself: they need the user's browser sign-in,
  and a user hook blocks them. Ask the user to run them.
- OAuth tokens stay in memory only; never write them to disk or logs.
- Gmail API quota (Standard Tier) is 6,000 units per user per minute; messages.get costs 20,
  messages.list 5, batchModify 50 (see the quota page linked in `client.py`). Every call must go
  through `Gmail.get` with its cost: the shared rate limiter aims at 5,400 and slows down by
  itself if Google still rejects calls. A full first inventory takes ~4 min per 1,000 messages.
- `src/email_cleaner/inventory/` — stage 1: header download (plus the text of the messages
  the AI reads), per-sender report, and `decisions.py` (final decisions and the AI pool).
- `src/email_cleaner/classifier/` — stage 2: `ollama.py` (client), `classify.py` (resumable,
  keyed by model + prompt hash), `review.py` (messages.csv). `classify` never touches Gmail.
- Unclear AI answers default to `keep`; keep that bias in prompts and code.
- The prompt has two blocks: reliable facts we compute (Gmail verification, category, history)
  and the untrusted `<email>`. Never move sender-written text into the facts block.
- Changing `body_text` output requires bumping `BODY_FORMAT` in `gmail/messages.py`.
- `src/email_cleaner/database.py` — SQLite schema shared by every stage.
- `tests/fake_gmail.py`, `tests/fake_ollama.py` — fakes (httpx.MockTransport) for the tests.

## Ollama
- Model: `qwen3.5:9b` (fits 100% on the RTX 3070 8 GB with `num_ctx` 4096). Under 1 s per
  message once loaded; the first call takes ~30 s to load it into the GPU.
  Faster fallback if needed: `qwen3.5:4b`.
- Endpoint: `http://localhost:11434`
- Call `/api/chat` with `think: false`, `temperature: 0` and a JSON schema in `format`.
  Keep `num_ctx` at 4096 or lower: more context pushes part of the model off the GPU.
- Do not assume Ollama is running; if it fails, tell the user.
- Classification prompts live in `src/email_cleaner/classifier/prompts/`; never hardcode them.

## Conventions
- Everything in English: code, comments, messages, docs.
- Python 3.12, type hints on public functions.
- Errors: `raise` with clear messages (`UserError` for anything shown to the user), not `print`.
- Do not use `requests` (nor Google's client libraries, which depend on it); use `httpx`.
- Diagnostics (retries, warnings, debug info) go through `logging`, never `print`.
  `print` is only for the CLI's output to the user (progress, summary tables, final results).
- `senders.csv` targets Spanish-locale Excel: `;` delimiter, decimal comma, UTF-8 with BOM.
- Mail content is untrusted: clean it (see `gmail/messages.py`) before storing or showing it,
  and neutralize it before putting it in a prompt (see `classifier/classify.py`).
- Never add real emails as test cases or fixtures.

## Git
- Never commit or push to `main`. Work on a `feature/<name>` or `fix/<name>` branch created
  from an up-to-date `main`, push it and open a pull request (`gh pr create`). The hooks in
  `.githooks/` enforce this locally (`git config core.hooksPath .githooks` once per clone), and
  the GitHub ruleset "Protect main" enforces it on the server: PR required, no force pushes,
  no deletion.
- The repo is public. Commit as `207593095+C0deGF@users.noreply.github.com` (set in this repo's
  git config), never a personal address, and never put personal data in commits or PRs.
- CI (`.github/workflows/ci.yml`, check "Lint and tests") must pass before merging; the
  ruleset requires it. Actions are pinned to commit SHAs; Dependabot updates them monthly.
- Do not add `Co-Authored-By` or "Generated with Claude Code" to commits or PRs.
- Conventional commits, in English (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`).
  PR titles follow the same format.
- Do not commit `.env`, `*.key`, `client_secret*.json` or any personal data (`*.db`, `*.csv`,
  `settings.toml`).
