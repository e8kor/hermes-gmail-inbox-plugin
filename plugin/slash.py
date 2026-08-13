"""In-session slash command handler for ``/gmail``.

Subcommands mirror the CLI: status, accounts, categorize, labels, unsubscribe.
Handlers return plain text for the chat UI.
"""
from __future__ import annotations

import json
from typing import Optional

from . import ai, api, tables, tools


def _as_dict(json_str: str) -> dict:
    try:
        return json.loads(json_str)
    except Exception:
        return {}


def _render_status(status_json: str) -> str:
    data = _as_dict(status_json)
    accs = data.get("accounts") or []
    if not accs:
        return "No accounts connected."
    rows = [{
        "id": a.get("id", ""),
        "name": a.get("name", ""),
        "email": a.get("email", ""),
        "primary": a.get("is_primary", False),
        "active": a.get("active", False),
    } for a in accs]
    return tables.render(rows, columns=[
        ("ID", "id"), ("Name", "name"), ("Email", "email"),
        ("Primary", "primary"), ("Active", "active"),
    ])


def _render_labels(labels_json: str) -> str:
    data = _as_dict(labels_json)
    labels = data.get("labels") or []
    if not labels:
        return "No labels."
    rows = [{
        "id": l.get("id", ""),
        "name": l.get("name", ""),
        "type": l.get("type", ""),
        "messages": l.get("messages", 0),
    } for l in labels]
    return tables.render(rows, columns=[
        ("ID", "id"), ("Name", "name"), ("Type", "type"), ("Messages", "messages"),
    ])


def _render_catchup(catchup_json: str) -> str:
    data = _as_dict(catchup_json)
    msgs = data.get("messages") or []
    out = [f"Account: {data.get('account', '')}  Since: {data.get('since_used', '')}  "
           f"Count: {data.get('count', 0)}  Marked read: {'yes' if data.get('marked_read') else 'no'}"]
    if data.get("dry_run"):
        out.append("(dry run — nothing marked read)")
    if msgs:
        out.append("")
        out.append(tables.render([{
            "from": m.get("from", ""), "subject": m.get("subject", "")[:40],
            "date": m.get("date", ""),
        } for m in msgs], columns=[
            ("From", "from"), ("Subject", "subject"), ("Date", "date"),
        ]))
    return "\n".join(out)


def _render_categorize(cat_json: str) -> str:
    data = _as_dict(cat_json)
    out = [f"Categorized {data.get('labeled', 0)} of {data.get('scanned', 0)} messages "
           f"(uncategorized: {data.get('uncategorized', 0)})"]
    if data.get("dry_run"):
        out.append("(dry run — no labels applied)")
    by_label = data.get("by_label") or {}
    if by_label:
        out.append("")
        out.append(tables.render([{"label": k, "count": v} for k, v in sorted(by_label.items(), key=lambda x: -x[1])],
                                 columns=[("Label", "label"), ("Count", "count")]))
    return "\n".join(out)



_HELP = """\
/gmail — Gmail inbox management plugin

CONNECT
  status                     Show plugin + account status
  accounts                   List connected accounts
  accounts switch <id>       Switch active account
  accounts remove <id>       Remove an account

INBOX
  categorize [query] [--max N] [--dry-run] [--account <a>]
                             Apply category labels by sender (additive, rules-based)
  categorize-ai [query] [--max N] [--account <a>]
                             Content-aware categorize via Critic+Judge (catches
                             senders not in rules, spots important + joke material)
  labels [--account <a>]     List Gmail labels
  catchup [--since <time>] [--max N] [--dry-run] [--account <a>]
                             Read unread mail since last catchup, mark as read
  unsubscribe <msg_id> [--confirm] [--method auto|oneclick|mailto]
                             Unsubscribe from a mailing list
  unsubscribe-ai --criteria <free text> [--query <query>] [--max N] [--confirm] [--account <a>]
                             AI-unsubscribe based on free-text criteria
                             (Critic+Judge); plan first, --confirm to execute
"""


def _handle(raw_args: str, ctx=None) -> Optional[str]:
    argv = raw_args.strip().split()
    if not argv or argv[0] in {"help", "-h", "--help"}:
        return _HELP

    sub = argv[0]

    if sub == "status":
        return _render_status(tools.gmail_status({}))

    if sub == "accounts":
        if len(argv) > 1 and argv[1] == "switch":
            if len(argv) < 3:
                return "Usage: /gmail accounts switch <id>"
            return tools.gmail_accounts({"action": "switch", "account": argv[2]})
        if len(argv) > 1 and argv[1] == "remove":
            if len(argv) < 3:
                return "Usage: /gmail accounts remove <id>"
            return tools.gmail_accounts({"action": "remove", "account": argv[2]})
        return _render_status(tools.gmail_accounts({"action": "list"}))

    if sub == "labels":
        account = ""
        for i in range(1, len(argv)):
            if argv[i] == "--account" and i + 1 < len(argv):
                account = argv[i + 1]
        return _render_labels(tools.gmail_labels({"account": account}))

    if sub == "categorize":
        # /gmail categorize [query] [--max N] [--dry-run] [--account <a>]
        query = "in:inbox"
        max_results = 500
        dry = False
        account = ""
        i = 1
        while i < len(argv):
            if argv[i] == "--max" and i + 1 < len(argv):
                max_results = int(argv[i + 1]); i += 2
            elif argv[i] == "--dry-run":
                dry = True; i += 1
            elif argv[i] == "--account" and i + 1 < len(argv):
                account = argv[i + 1]; i += 2
            else:
                query = " ".join(argv[i:]); break
        return _render_categorize(tools.gmail_categorize({
            "query": query, "max_results": max_results,
            "dry_run": dry, "account": account,
        }))

    if sub == "categorize-ai":
        # /gmail categorize-ai [query] [--max N] [--account <a>]
        # Robust parser: collect flags anywhere, remaining tokens are the query.
        flags = {"--max", "--account"}
        query_parts = []
        max_results = 50
        account = ""
        i = 1
        while i < len(argv):
            tok = argv[i]
            if tok in flags:
                if i + 1 < len(argv):
                    if tok == "--max":
                        try:
                            max_results = int(argv[i + 1])
                        except ValueError:
                            return f"Invalid --max value: {argv[i+1]}"
                    elif tok == "--account":
                        account = argv[i + 1]
                    i += 2
                else:
                    i += 1
            else:
                query_parts.append(tok)
                i += 1
        query = " ".join(query_parts).strip() or "in:inbox"
        if ctx is None:
            return "AI categorization requires a live session context. Run from the Hermes chat."
        result = ai.categorize_ai(ctx, query=query, max_results=max_results, account=account)
        if not result.get("ok"):
            return f"categorize-ai failed: {result.get('error')}"
        lines = [f"AI categorized {result.get('applied',0)} of {result.get('scanned',0)} messages "
                 f"(verdict {result.get('verdict')}, score {result.get('final_score')}/10):"]
        for label, n in sorted(result.get("by_label", {}).items(), key=lambda x: -x[1]):
            lines.append(f"  {label}: {n}")
        imp = result.get("important", [])
        if imp:
            lines.append("\nImportant (needs your attention):")
            for it in imp:
                lines.append(f"  • {it.get('subject','')} — {it.get('reason','')}")
        if result.get("joke_count"):
            lines.append(f"\n{result['joke_count']} message(s) saved under 'Joke Material'.")
        return "\n".join(lines)

    if sub == "catchup":
        # /gmail catchup [--since <time>] [--max N] [--dry-run] [--account <a>]
        flags = {"--since", "--max", "--dry-run", "--account"}
        since = ""
        max_results = 200
        dry = False
        account = ""
        i = 1
        while i < len(argv):
            tok = argv[i]
            if tok == "--since":
                parts = []
                j = i + 1
                while j < len(argv) and argv[j] not in flags:
                    parts.append(argv[j]); j += 1
                since = " ".join(parts).strip()
                i = j
            elif tok == "--max" and i + 1 < len(argv):
                try:
                    max_results = int(argv[i + 1])
                except ValueError:
                    return f"Invalid --max value: {argv[i+1]}"
                i += 2
            elif tok == "--dry-run":
                dry = True; i += 1
            elif tok == "--account" and i + 1 < len(argv):
                account = argv[i + 1]; i += 2
            else:
                i += 1
        return _render_catchup(tools.gmail_catchup({
            "since": since, "max_results": max_results,
            "dry_run": dry, "account": account,
        }))

    if sub == "unsubscribe":
        # /gmail unsubscribe <msg_id> [--confirm] [--method ...] [--account <a>]
        if len(argv) < 2:
            return "Usage: /gmail unsubscribe <msg_id> [--confirm] [--method auto|oneclick|mailto]"
        mid = argv[1]
        confirm = False
        method = "auto"
        account = ""
        i = 2
        while i < len(argv):
            if argv[i] == "--confirm":
                confirm = True; i += 1
            elif argv[i] == "--method" and i + 1 < len(argv):
                method = argv[i + 1]; i += 2
            elif argv[i] == "--account" and i + 1 < len(argv):
                account = argv[i + 1]; i += 2
            else:
                i += 1
        return tools.gmail_unsubscribe({
            "message_id": mid, "confirm": confirm, "method": method, "account": account,
        })

    if sub == "unsubscribe-ai":
        # /gmail unsubscribe-ai --criteria <free text> [--query <query>] [--max N] [--confirm] [--account <a>]
        flags = {"--max", "--confirm", "--account", "--criteria", "--query"}
        criteria = ""
        query = ""
        max_results = 50
        confirm = False
        account = ""
        i = 1
        while i < len(argv):
            tok = argv[i]
            if tok == "--max" and i + 1 < len(argv):
                max_results = int(argv[i + 1]); i += 2
            elif tok == "--confirm":
                confirm = True; i += 1
            elif tok == "--account" and i + 1 < len(argv):
                account = argv[i + 1]; i += 2
            elif tok in ("--criteria", "--query"):
                # Collect everything up to the next flag as the value.
                parts = []
                j = i + 1
                while j < len(argv) and argv[j] not in flags:
                    parts.append(argv[j]); j += 1
                value = " ".join(parts).strip()
                if tok == "--criteria":
                    criteria = value
                else:
                    query = value
                i = j
            elif tok in flags:
                i += 1
            else:
                i += 1  # stray token, ignore
        if not criteria:
            return ("Usage: /gmail unsubscribe-ai --criteria <free text> "
                    "[--query <query>] [--max N] [--confirm] [--account <a>]\n"
                    "e.g. /gmail unsubscribe-ai --criteria 'shopping promos and coupons' "
                    "--query 'in:inbox newer_than:30d'")
        query = query or "in:inbox"
        if ctx is None:
            return "AI unsubscribe requires a live session context. Run from the Hermes chat."
        result = ai.unsubscribe_ai(ctx, criteria=criteria, query=query,
                                   max_results=max_results, account=account,
                                   confirm=confirm)
        if not result.get("ok"):
            return f"unsubscribe-ai failed: {result.get('error')}"
        lines = [f"AI unsubscribe scan ({result.get('scanned',0)} msg, "
                 f"{result.get('candidates',0)} unsubscribable):"]
        to_unsub = result.get("to_unsubscribe", [])
        if not to_unsub:
            lines.append("  Nothing matched your criteria.")
        else:
            for item in to_unsub:
                status = ""
                if result.get("confirmed"):
                    status = " -> done" if item.get("success") else " -> failed"
                lines.append(f"  • {item.get('from','')} — {item.get('subject','')[:40]}{status}")
                if item.get("reason"):
                    lines.append(f"      ({item['reason']})")
        if not result.get("confirmed") and to_unsub:
            lines.append(f"\n{len(to_unsub)} sender(s) would be unsubscribed. "
                         "Re-run with --confirm to execute.")
        return "\n".join(lines)

    return _HELP
