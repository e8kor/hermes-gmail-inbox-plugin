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
