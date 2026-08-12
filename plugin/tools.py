"""Tool handlers — the code that runs when the LLM calls gmail-inbox tools.

All handlers return JSON strings and never raise.
"""
from __future__ import annotations

import json
from typing import Any, Dict

from . import api


def _ok(**kw) -> str:
    return json.dumps({"success": True, **kw}, ensure_ascii=False)


def _err(message: str, **kw) -> str:
    return json.dumps({"success": False, "error": message, **kw}, ensure_ascii=False)


def gmail_status(args: dict, **kwargs) -> str:
    try:
        return _ok(**api.status())
    except Exception as exc:
        return _err(str(exc))


def gmail_categorize(args: dict, **kwargs) -> str:
    try:
        result = api.categorize(
            account_arg=args.get("account", ""),
            query=args.get("query", "in:inbox"),
            max_results=int(args.get("max_results", 500)),
            dry_run=bool(args.get("dry_run", False)),
        )
        return _ok(**result)
    except Exception as exc:
        return _err(str(exc))


def gmail_unsubscribe(args: dict, **kwargs) -> str:
    mid = (args.get("message_id") or "").strip()
    if not mid:
        return _err("message_id is required.")
    try:
        result = api.unsubscribe(
            account_arg=args.get("account", ""),
            message_id=mid,
            method=args.get("method", "auto"),
            confirm=bool(args.get("confirm", False)),
        )
        return _ok(**result)
    except Exception as exc:
        return _err(str(exc))


def gmail_accounts(args: dict, **kwargs) -> str:
    action = (args.get("action") or "list").strip().lower()
    try:
        if action == "list":
            return _ok(**api.status())
        if action == "switch":
            target = args.get("account", "")
            if not target:
                return _err("account is required to switch.")
            # resolve to an id
            accs = api.accounts()
            key = target.strip().lower()
            if key in accs:
                aid = key
            elif key in ("primary", "default", "main"):
                aid = "primary"
            else:
                aid = next((a for a, acc in accs.items()
                            if (acc.get("name") or "").lower() == key
                            or (acc.get("email") or "").lower() == key), "")
            if not aid or aid not in accs:
                return _err(f"Account '{target}' not found.")
            if api.set_active_account(aid):
                return _ok(message=f"Switched active account to {aid}.", active=aid)
            return _err(f"Could not switch to '{target}'.")
        if action == "add":
            # Register a new account. Requires a token to have been stored via auth.
            target = args.get("account", "")
            if not target:
                return _err("account id is required to add.")
            try:
                info = api.discover_account(target)
                return _ok(message=f"Account added: {info['email']}", **info)
            except Exception as exc:
                return _err(str(exc))
        if action == "remove":
            target = args.get("account", "")
            if not target:
                return _err("account is required to remove.")
            accs = api.accounts()
            key = target.strip().lower()
            aid = key if key in accs else next(
                (a for a, acc in accs.items()
                 if (acc.get("name") or "").lower() == key
                 or (acc.get("email") or "").lower() == key), "")
            if not aid:
                return _err(f"Account '{target}' not found.")
            if api.remove_account(aid):
                return _ok(message=f"Removed account {aid}.", removed=aid)
            return _err(f"Could not remove '{target}'.")
        return _err(f"Unknown action: {action}")
    except Exception as exc:
        return _err(str(exc))


def gmail_labels(args: dict, **kwargs) -> str:
    try:
        labels = api.list_labels(args.get("account", ""))
        return _ok(labels=labels, count=len(labels))
    except Exception as exc:
        return _err(str(exc))


def gmail_label(args: dict, **kwargs) -> str:
    mids = args.get("message_ids") or []
    label = (args.get("label") or "").strip()
    if not mids:
        return _err("message_ids is required.")
    if not label:
        return _err("label is required.")
    try:
        result = api.apply_label(args.get("account", ""), list(mids), label)
        return _ok(**result)
    except Exception as exc:
        return _err(str(exc))


def gmail_catchup(args: dict, **kwargs) -> str:
    try:
        result = api.catchup(
            account_arg=args.get("account", ""),
            since=args.get("since", ""),
            max_results=int(args.get("max_results", 200)),
            mark_read=bool(args.get("mark_read", True)),
            dry_run=bool(args.get("dry_run", False)),
        )
        return _ok(**result)
    except Exception as exc:
        return _err(str(exc))
