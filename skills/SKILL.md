---
name: gmail-inbox-organization
description: "Sort, categorize, and organize a Gmail inbox via the API."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Gmail, Email, Labels, Filters, Inbox, Organization, Google]
    related_skills: [google-workspace, email-inbox-triage]
---

# Gmail Inbox Organization

Bulk-sort and categorize a Gmail inbox using the Gmail API directly (via the
`googleapiclient` Python client). This is the class of work for "sort my mail",
"categorize my inbox", "clean up my Gmail", "set up auto-filters". It is
complementary to `google-workspace` (which owns the OAuth setup + thin CLI) and
`email-inbox-triage` (which owns thread-level prioritization and reply policy).

## When to Use

> **Prefer the plugin when available.** If the `gmail-inbox` Hermes plugin is
> installed (tools `gmail_status`/`gmail_categorize`/`gmail_unsubscribe`/
> `gmail_accounts`/`gmail_labels`/`gmail_label`/`gmail_catchup`, `/gmail` slash, and
> `hermes gmail-inbox` CLI), use those tools instead of hand-rolling the API
> calls below — the plugin already implements categorize/unsubscribe/
> multi-account with all the pitfalls handled. Use this skill's raw-API
> patterns for one-off scripts or when the plugin isn't present. This skill
> absorbed `gmail-inbox-categorization` (older, thinner) — it's the single
> canonical Gmail-organization skill.

- "Sort / categorize / organize my Gmail inbox."
- "Apply labels to my mail."
- "Set up Gmail auto-filters so mail sorts itself."
- "Clean up a large inbox backlog."
- "Unsubscribe from newsletters / annoying shop emails."
- "Switch between multiple Google accounts."

## Prerequisites

- Google OAuth already set up (see `google-workspace` skill). Token at
  `~/.hermes/google_token.json`.
- **WSL note:** the system `python3` is externally-managed (PEP 668). Run all
  scripts with the Hermes venv interpreter:
  `/home/eugene/.hermes/hermes-agent/venv/bin/python`. Install deps with
  `uv pip install --python <venv>/bin/python <pins>` (the venv has no pip).

## Core Workflow

### 1. Survey before acting
- Get the true inbox size by paging with `nextPageToken` — a single
  `messages().list()` caps at 500 and `resultSizeEstimate` is often stale.
- Pull the sender breakdown (`from` field) to design label mappings.
- Check existing user labels (`labels().list()`, filter `type == 'user'`) and
  reuse them rather than creating duplicates.

### 2. Categorize the backlog (additive, reversible)
- Map sender substrings -> label IDs.
- For each label, run `messages().list(q='from:(a OR b OR c)')`, page through
  ALL ids, then apply with `batchModify` in chunks of ~1000:
  `svc.users().messages().batchModify(userId='me', body={'ids': chunk, 'addLabelIds': [label_id]})`.
- **Default to additive only** (add labels, never archive/delete) unless the
  user explicitly opts into archiving. Adding labels is reversible; archiving
  is the aggressive step.

### 3. Set up auto-filters (for new mail)
- Create filters so future mail self-labels:
  `svc.users().settings().filters().create(userId='me', body={'criteria': {'query': q}, 'action': {'addLabelIds': [label_id]}})`.
- **REQUIRES the `gmail.settings.basic` scope** — see Pitfalls. This scope is
  NOT in the default google-workspace scope set; you must add it to
  `setup.py`'s SCOPES and re-run the OAuth flow before filter creation works.

### 4. Verify by reading message labelIds — NOT cached counts
- The authoritative check is fetching individual messages and reading their
  `labelIds`. Cached counts lie (see Pitfalls).

### 5. AI content-aware categorization (Critic+Judge loop)
Rules-based sender mapping only catches KNOWN senders. For content-aware
classification — catching senders not in the rules, flagging *important* mail
(real person, deadline, security, payment, job), and spotting *hilarious spam*
— use the host LLM in a **Critic+Judge loop**, the same pattern as the LinkedIn
plugin's article loop but applied to classification:

1. **Classifier** proposes a label (from the rule vocab + "No Action"), plus
   `important` and `joke_material` boolean flags and a one-line reason, per
   message — input is `id | from | subject | snippet` fetched via
   `users().messages().get(format='metadata')`.
2. **Critic** reviews the batch, returns a score (1-10) + specific feedback
   (misclassifications, missed important/joke signals).
3. **Judge** decides accept vs. revise.
4. Loop 2 passes; best accepted pass wins. Apply labels additively.

Key details:
- Use `ctx.llm.complete_structured(...)` with a per-message `items[]` JSON
  schema (`required: ["id","label","important","joke_material","reason"]`).
- A per-message `items[]` array beats one call per message — batch the whole
  digest in a single structured completion.
- This is a **`ctx`-only slash command** (like LinkedIn's `prepare`): registered
  tools and the CLI get no `ctx`, so agentic AI categorization runs only from a
  `/gmail categorize-ai` slash handler, with rules-based `categorize` as the
  non-ctx fallback.
- **Joke detection is subjective** — the LLM tags obviously absurd scam attempts
  but won't always match the user's exact humor; expect tuning.
- See `references/ai-categorization.md` for the full loop shape and schema.

### 6. AI unsubscribe by free-text criteria (Critic+Judge)
Beyond unsubscribing from one known message, the same Critic+Judge loop decides
WHICH senders to opt out of given a user's free-text criteria (e.g. "shopping
promos and coupons", "newsletters I never open"):

1. Fetch candidate messages with unsubscribe capability metadata — fetch the
   `List-Unsubscribe` / `List-Unsubscribe-Post` headers and derive a usable
   `method` (`oneclick` | `mailto` | `none`) per message, applying the same
   safety rule as the single-message unsubscribe (only RFC 8058 one-click or
   mailto are actionable; a bare URL without the One-Click header is refused).
2. **Pre-filter to actionable candidates** (method != 'none') so the model never
   "decides" to unsubscribe something it can't.
3. **Decider** proposes `unsubscribe: bool` + reason per message against the
   criteria. **Critic** scores it (flag wrong calls, missing senders, impossible
   actions). **Judge** accepts/revises. Conservative bias: unsubscribe only on a
   clear criteria match AND usable method.
4. **Plan-then-confirm**: with `confirm=False` return the plan (sender, subject,
   method, reason) without executing; `confirm=True` executes the accepted ones
   via the plugin's safe `unsubscribe()`. Unsubscribing is a side effect on the
   user's behalf — never fire it without an explicit confirm.

- This is a `ctx`-only slash command (`/gmail unsubscribe-ai`), mirroring
  `categorize-ai`.
- **Two free-form args pitfall:** a command taking BOTH free-text criteria AND a
  Gmail query must give each its own named flag (`--criteria` and `--query`),
  each consuming tokens up to the next flag. Positionally disambiguating two
  free-form values silently swallows the second into the first.
- See `references/unsubscribe-and-multi-account.md` for the List-Unsubscribe
  header shapes and safety rule, and `references/ai-categorization.md` for the
  loop skeleton (the decision-loop variant reuses the same critic/judge shape).

### 7. Catch-up: read unread since last catchup, then mark read
"Read my unread mail since last time and mark it read" — a bounded inbox-drain
with a persisted watermark so the next run only shows newer mail:

1. **Determine the boundary.** A user-supplied time (`7 days`, `N hours`, ISO
   date) overrides the stored per-account `last_catchup` timestamp; if neither
   exists, fall back to all unread. Persist it as a per-account key
   (`settings["last_catchup_<account_id>"]`), not a global — each account has
   its own watermark.
2. **Query** `in:inbox is:unread` plus an `after:YYYY/MM/DD` filter derived from
   the boundary (convert epoch→UTC date). Fetch metadata + snippet via
   `fetch_messages`.
3. **Mark read** with `batchModify(body={'ids': chunk, 'removeLabelIds':
   ['UNREAD']})` in ~1000 chunks — NOT by re-archiving or moving; removing the
   UNREAD label is the read action.
4. **Persist the watermark = now** after a real run (never after a `dry_run` —
   same dry-run-must-not-persist rule as categorization).
5. Expose `dry_run` so the user can preview what would be caught up without
   marking anything read or advancing the watermark.

Pitfalls: use `removeLabelIds:['UNREAD']`, not `addLabelIds`; always verify by
re-reading a message's `labelIds` and confirming `UNREAD` is gone (cached
counts lie here too). The slash/CLI `--since` value is free-form (`7 days`) so
give it its own named flag that consumes tokens to the next flag — same
two-free-form-args rule as `unsubscribe-ai`.

## Pitfalls

- **`gmail.settings.basic` scope missing → 403 "insufficient authentication
  scopes" on filter creation.** The default google-workspace SCOPES list has
  gmail.readonly/send/modify but NOT settings.basic. Add
  `https://www.googleapis.com/auth/gmail.settings.basic` to `setup.py` SCOPES
  and re-run the OAuth flow (new auth URL, user re-approves, exchange code).
  Filter creation silently fails with 403 until this is done.
- **Restricted Google scopes fail with `400 invalid_scope` on an unverified
  consumer app; non-sensitive scopes pass.** When extending the shared Google
  token to another Google API, a **restricted** scope (e.g. `youtube.update`,
  `youtube`, full `drive`/`gmail` write) is rejected at the *authorization URL*
  step with `Error 400: invalid_scope` unless the Cloud project has passed app
  verification (or is in an approved org). The **non-sensitive** sibling
  (`youtube.readonly`) goes through fine. Diagnosis: Google returns a JSON
  `{valid=[...], invalid=[...]}` split in the browser error. Workaround: request
  only the non-restricted scopes you actually need for the read part (feed,
  subscriptions), and tell the user that mutating restricted scopes (subscribe/
  unsubscribe, "not interested") require the app to be verified or the user to
  authorize those actions manually in the YouTube UI. Do NOT retry the same URL
  — remove the restricted scope from `setup.py` SCOPES, regenerate the URL,
  and have the user re-approve with the reduced set.
- **Cached counts are unreliable after `batchModify`.** Both
  `resultSizeEstimate` (from `messages().list`) and label `messagesTotal`
  (from `labels().get`) can report 0 or stale values right after bulk label
  application. Do NOT trust them for verification. Fetch a random sample of
  messages and read their actual `labelIds` instead.
- **`label:<id>` search can return 0** even when labels are applied. Same
  root cause — the search index lags. Direct message inspection is the
  source of truth.
- **Dry-run must not persist progress.** If a dry-run writes the "already
  assigned" set to the progress file, the real run sees everything as done
  and skips it. Only save progress when actually mutating.
- **Search caps at 500 results per page.** Always loop on `nextPageToken` to
  get the full set; a single call silently truncates.
- **Confirm the user's scope before bulk work.** A 54k-message inbox is a
  long job; ask whether to do the whole backlog, just recent mail, and
  whether to archive. Default to additive labeling when the user is
  non-responsive.
- **Do NOT restrict a monitoring cron job's `enabled_toolsets` to only the
  plugin tools.** A `no_agent=false` (LLM) cron job with `enabled_toolsets:
  ["gmail"]` left the model without its standard tool context, causing it to
  hallucinate a nonexistent `get_available_tools` call and fail the entire run
  with `RuntimeError: Model generated invalid tool call`. **Fix:** leave
  `enabled_toolsets` empty (full toolset) so the cron agent gets its normal
  tools plus the plugin's. Reliability over token savings on a recurring job.

## Support Files

- `references/ai-categorization.md` — the Critic+Judge content-aware
  categorization loop: schemas, prompt skeleton, and the ctx-only constraint.
- `references/gmail-api-quirks.md` — detailed notes on the Gmail API quirks
  (stale counts, scope requirements, batch limits) and a reusable
  categorization script pattern.
- `references/catchup-read-and-mark.md` — the read-unread-then-mark-read
  pattern with a persisted per-account watermark (the `catchup` command).
