# Hermes Gmail Inbox Plugin

Categorize, triage, and manage your **Gmail inbox** from [Hermes Agent](https://github.com/e8kor/hermes-agent)
— auto-label by sender, unsubscribe from newsletters, multi-account, and a catch-up reader.
Uses your existing Google OAuth (the `google-workspace` shared token).

- **Categorize** — apply labels based on sender rules (additive only, never destructive).
- **Unsubscribe** — one-click / mailto via the `List-Unsubscribe` header.
- **Multi-account** — connect several Google accounts and switch at runtime.

## Install (community)

Requires [Hermes Agent](https://github.com/e8kor/hermes-agent), Python 3.9+, and a Google OAuth
token with Gmail scopes (the shared `google_token.json` from the google-workspace setup).

```bash
git clone https://github.com/e8kor/hermes-gmail-inbox-plugin.git
cd hermes-gmail-inbox-plugin
./install.sh                      # copies plugin + installs deps (google-api-python-client)
hermes plugins enable gmail-inbox # takes effect next session
hermes gmail-inbox auth           # register your primary account
```

## Package layout

```
hermes-gmail-inbox-plugin/
├── install.sh        # one-shot installer
├── requirements.txt  # pip deps
├── plugin/           # the plugin source (→ ~/.hermes/plugins/gmail-inbox)
├── scripts/          # cron helper (gmail_collect.py)
├── skills/           # bundled SKILL.md guidance
└── LICENSE           # MIT
```

## License

MIT — see [LICENSE](LICENSE).

---

# gmail-inbox plugin

Categorize, triage, and manage your Gmail inbox from Hermes.

## Features

- **Categorize** — apply category labels to inbox messages based on sender
  (Online Stores, News, Geek News, Github, Social Networks, etc.). Additive
  only; never archives or deletes.
- **Unsubscribe** — parse a message's `List-Unsubscribe` header and use the
  one-click URL or mailto address to stop newsletters.
- **Multi-account** — connect multiple Google accounts and switch the active
  one.

## Setup

The primary account reuses the Hermes-wide Google token (from the
`google-workspace` skill setup). To register it:

```bash
hermes gmail-inbox auth
```

To add another Google account:

```bash
hermes gmail-inbox auth <account_id>
```

## Usage

### CLI

```bash
hermes gmail-inbox status
hermes gmail-inbox accounts list
hermes gmail-inbox accounts switch <id>
hermes gmail-inbox categorize --query "in:inbox newer_than:7d" --max 200
hermes gmail-inbox labels
hermes gmail-inbox unsubscribe <message_id> --confirm
```

### Slash command

```
/gmail status
/gmail accounts
/gmail accounts switch <id>
/gmail categorize [query] [--max N] [--dry-run]
/gmail labels
/gmail unsubscribe <msg_id> [--confirm]
```

### Chat tools

The plugin exposes `gmail_status`, `gmail_categorize`, `gmail_unsubscribe`,
`gmail_accounts`, and `gmail_labels` tools to the agent.

## Categorization rules

Default sender→label rules live in `api.py` (`DEFAULT_RULES`). Override them
via the plugin settings store (`~/.hermes/gmail-inbox/store.json` →
`settings.rules`).

## Data

- `~/.hermes/gmail-inbox/store.json` — accounts, active account, settings
- `~/.hermes/gmail-inbox/tokens.json` — per-account OAuth tokens (0600)

## Table output

List and detail commands render as aligned monospace tables in the terminal, not raw JSON.
