# email-cleaner

Clean up a large Gmail mailbox without sending your mail to any AI service. The rules and the
model run on your own computer.

## Status

- [x] **Inventory:** reads the headers and suggests what to do with each sender
- [x] **Classification:** a local model (Ollama) labels the doubtful messages one by one
- [x] **Review:** approve or override the suggestions in the `decision` column of the CSV
- [x] **Execution:** move what was approved to the Trash, with a log to undo it

`inventory` **only reads**: it signs in with the `gmail.readonly` permission, so Google itself
blocks any change. `report` and `classify` do not connect to Gmail at all. Only `trash` and `restore` ask for `gmail.modify`, which can move
messages to the Trash but cannot delete them permanently.

## Installation

Requires [uv](https://docs.astral.sh/uv/). uv downloads the right Python version (3.12) by
itself.

```
uv sync
```

The classification needs [Ollama](https://ollama.com) running, with this model (about 7 GB; it
fits entirely in an 8 GB GPU):

```
ollama pull qwen3.5:9b
```

## Google sign-in setup (once)

email-cleaner signs in with Google (OAuth) through your own Google Cloud project, so no
password is ever typed or stored. Creating it is free and takes about 15 minutes:

1. Go to [console.cloud.google.com](https://console.cloud.google.com/) and create a project
   (e.g. `email-cleaner`).
2. Open [Gmail API](https://console.cloud.google.com/apis/library/gmail.googleapis.com) for that
   project and click **Enable**.
3. Go to **Google Auth Platform** and click **Get started**:
   - App name `email-cleaner`, your email as support contact.
   - Audience: **External**.
   - Finish the wizard.
4. **Audience** > **Test users** > add your Gmail address. Leave the app in **Testing**.
5. **Data access** > **Add or remove scopes** > tick `.../auth/gmail.readonly` and
   `.../auth/gmail.modify` > save.
6. **Clients** > **Create client** > type **Desktop app** > create, then **Download JSON**.
7. Save that file as `client_secret.json` in your data folder (`email-cleaner-data` in your home
   folder). It identifies your app, not your account, but keep it out of git all the same.

When you sign in, Google warns that the app "hasn't been verified": it is your own app, click
**Continue**. Apps in Testing get a 7-day authorization; email-cleaner keeps none anyway and asks
you to sign in on every run that connects. Revoke access whenever you want at
[myaccount.google.com/connections](https://myaccount.google.com/connections).

## Usage

```
uv run email-cleaner inventory --limit 2000   # try it with the most recent messages
uv run email-cleaner inventory                # full mailbox; can be stopped and resumed
uv run email-cleaner report                   # rebuild the CSVs without connecting
uv run email-cleaner classify --limit 20      # try the AI on a few doubtful messages
uv run email-cleaner classify                 # classify all of them; can be stopped and resumed
uv run email-cleaner trash --dry-run          # show what would go to the Trash
uv run email-cleaner trash                    # move it, after typing "trash" to confirm
uv run email-cleaner restore                  # undo the last trash run (within 30 days)
```

### Classification

The messages the rules cannot settle go to the AI one by one: every message of an `ai` sender,
and the ones from `delete` or `review` senders whose subject looks like an invoice, order or
appointment. For those, `inventory` also downloads the text of the message (the plain or HTML
part, without attachments, one line per paragraph, links reduced to their domain, cut to 2,000
characters) and what Gmail verified about the sender (its DKIM, SPF and DMARC checks).
`classify` sends Ollama, on your computer, two separate blocks: reliable facts (whether Gmail
verified the sender, the Gmail category, how many messages you got from that sender, how many you
opened and whether you ever wrote to them) and the email itself (sender, date, subject and text).
It stores a category, `keep` or `delete`, and a short reason. It skips what is already classified, so it can be stopped and resumed; editing the
prompts in `src/email_cleaner/classifier/prompts/` makes it classify everything again.

The answers land in `messages.csv`, one row per message, with a link that opens it in Gmail.
When in doubt the model is told to keep, it may only call something phishing with concrete
evidence (such as failed checks or a look-alike domain), and the email text is treated as data,
never as instructions, but it can be wrong: look at the `delete` rows and write `keep` in the `decision`
column wherever you disagree (or `delete` where it was too careful).

### Cleaning up

`trash` takes the final decisions: for each sender, what you wrote in the `decision` column of
`senders.csv` (`delete`, `review`, `ai` or `keep`), otherwise the suggestion; for each message
the AI looked at, what you wrote in `messages.csv` (`delete` or `keep`), otherwise the AI's
answer. It moves to the Trash every message from the `delete` senders except the ones the AI
looks at, plus the messages marked `delete` one by one; starred messages never. It refuses to run
on a partial inventory, shows a summary and only acts after you type `trash`. Everything it moves is logged in `mail.db`, so
`restore` (or `restore --run <id>`) can take it back out while Gmail keeps it: 30 days.

`inventory` opens the browser to sign in with Google. Data is stored in `email-cleaner-data`, in
your home folder (change it with `--data`):

| File | Contents |
| --- | --- |
| `senders.csv` | One row per sender. Fill in the `decision` column; it is kept across runs |
| `messages.csv` | One row per message the AI looks at, with its answer and a `decision` column |
| `mail.db` | SQLite with the headers, snippets, the text of the AI's messages and its answers |
| `settings.toml` | Your protected domains and thresholds |
| `client_secret.json` | Your Google OAuth client (see the setup above) |

### Suggestions

| Suggestion | When |
| --- | --- |
| `keep` | You have written to them, they have starred messages, or it is a protected domain |
| `ai` | Not bulk mail, or every subject looks like an invoice, order or appointment |
| `delete` | Bulk mail and at least 80 % unread |
| `review` | Bulk mail you open sometimes |

Bulk mail means list headers (`List-Unsubscribe`, `List-Id`, `Precedence`) or anything Gmail
files outside Primary (Promotions, Social, Updates, Forums). For `delete` and `review`, the
messages whose subject looks like an invoice, order or appointment are left out: they go to
the AI one by one, and the `reason` column says how many.

With `--limit`, older sent messages are missing and some contacts may be left unprotected. Only
make decisions with the full inventory.

## Privacy

- It only talks to Google (`accounts.google.com`, `oauth2.googleapis.com`,
  `gmail.googleapis.com`) and to Ollama on your own computer.
- It downloads headers and Gmail's short snippet of every message, and the text (up to 2,000
  characters, no attachments) only of the messages the AI looks at.
- The AI runs in Ollama on your computer: no message is sent to any AI service.
- Reading uses the `gmail.readonly` permission and does not mark anything as read. The only
  change it can make is adding or removing the Trash label, with `trash` and `restore`.
- Tokens only live in memory while the program runs; nothing is saved to disk.
- Local data is **not encrypted** and includes senders, subjects, snippets and message texts.
- Spam and Trash are not included.

## Project layout

```
src/email_cleaner/
├── cli.py            command line (entry point: email-cleaner)
├── settings.py       personal settings (settings.toml)
├── database.py       local SQLite schema, shared by every stage
├── errors.py
├── gmail/            Gmail API access
│   ├── auth.py       sign in with Google (OAuth, loopback + PKCE)
│   ├── client.py     API requests: retries, quota, parallel fetches
│   └── messages.py   parses API messages (untrusted content)
├── inventory/        stage 1
│   ├── sync.py       downloads headers (and the AI's message texts), resumable
│   ├── report.py     per-sender suggestions and senders.csv
│   └── decisions.py  final decisions (yours, else the suggestion) and the AI's messages
├── classifier/       stage 2: local AI
│   ├── ollama.py     client for the local Ollama server
│   ├── classify.py   asks the model about each message, resumable
│   ├── review.py     messages.csv
│   └── prompts/      the prompts: edit them to tune the classification
└── cleanup/          stage 4: the only code that changes the mailbox
    └── trash.py      trash and restore, with a log
tests/                fake Gmail API and Ollama, with made-up messages
```

## Development

```
git config core.hooksPath .githooks   # once per clone
uv run pytest
uv run ruff check .
```

`main` only changes through pull requests. Create a `feature/<name>` or `fix/<name>` branch,
use [conventional commits](https://www.conventionalcommits.org/) in English, push the branch
and open a pull request. The hooks in `.githooks/` refuse commits and pushes to `main`, and on
GitHub a ruleset requires the pull request and its **Lint and tests** check
([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) to pass. Dependabot opens a pull request
each month for new versions of the actions and the Python dependencies.

The tests use a fake Gmail API and a fake Ollama with made-up messages, so CI needs no secrets.
Do not add real emails as test cases.

## License

[MIT](LICENSE): use, change and share it freely, keeping the copyright notice.
