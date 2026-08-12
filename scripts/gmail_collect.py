#!/usr/bin/env python3
"""Collect recent Gmail mail (inbox + spam) into a compact digest for the
gmail-monitor cron agent to review.

Prints a JSON digest to stdout. The agent job reads this, decides what's
important / hilarious, applies labels, and sends notifications.

Usage: python3 gmail_collect.py [--hours 24] [--max 200]
"""
import argparse
import json
import os
import sys
import importlib.util

HERMES_HOME = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
PLUGIN_API = os.path.join(HERMES_HOME, "plugins", "gmail-inbox", "api.py")


def _load_api():
    mod_name = "hermes_plugins.gmail_inbox"
    spec = importlib.util.spec_from_file_location(mod_name, PLUGIN_API)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _get_service(api):
    """Build a Gmail service for the active account."""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    token = api._token_for(api.active_account_id() or "primary")
    if not token:
        return None, None
    creds = Credentials.from_authorized_user_info(token)
    return build("gmail", "v1", credentials=creds, static_discovery=False), api.active_account_id()


def _fetch(api, svc, query, max_results):
    """Fetch message metadata (From, Subject, Date, snippet) for a query."""
    out = []
    tok = None
    while len(out) < max_results:
        r = svc.users().messages().list(
            userId="me", q=query, maxResults=min(100, max_results - len(out)),
            pageToken=tok,
        ).execute()
        for m in r.get("messages", []):
            try:
                mm = svc.users().messages().get(
                    userId="me", id=m["id"], format="metadata",
                    metadataHeaders=["From", "Subject", "Date", "List-Unsubscribe"],
                ).execute()
            except Exception:
                continue
            hdrs = {h.get("name", ""): h.get("value", "") for h in mm.get("payload", {}).get("headers", [])}
            out.append({
                "id": m["id"],
                "from": hdrs.get("From", ""),
                "subject": hdrs.get("Subject", ""),
                "date": hdrs.get("Date", ""),
                "snippet": mm.get("snippet", "")[:200],
                "has_unsub": bool(hdrs.get("List-Unsubscribe", "")),
            })
        tok = r.get("nextPageToken")
        if not tok:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--max", type=int, default=200)
    args = ap.parse_args()

    api = _load_api()
    svc, aid = _get_service(api)
    if not svc:
        print(json.dumps({"error": "No Gmail account available."}))
        sys.exit(1)

    window = f"newer_than:{args.hours}h"
    inbox = _fetch(api, svc, f"in:inbox {window}", args.max)
    spam = _fetch(api, svc, f"in:spam {window}", args.max)

    digest = {
        "account": aid,
        "window_hours": args.hours,
        "inbox_count": len(inbox),
        "spam_count": len(spam),
        "inbox": inbox,
        "spam": spam,
    }
    print(json.dumps(digest, ensure_ascii=False))


if __name__ == "__main__":
    main()
