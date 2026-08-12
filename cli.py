"""CLI subcommand tree for ``hermes gmail-inbox``.

    CONNECT   status, accounts, auth, setup
    INBOX     categorize, labels, unsubscribe
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from . import api


def _print_accounts(accs: Dict[str, Any], active: str) -> None:
    if not accs:
        print("  No accounts connected.")
        return
    for aid, acc in accs.items():
        mark = "*" if aid == active else " "
        print(f"  {mark} {aid:<10} {acc.get('name',''):<20} {acc.get('email','')}")

def _print_labels(labels) -> None:
    for l in labels:
        print(f"  {l['name']:<24} {l['id']:<12} {l['messages']:>6} msgs")


# ---------------------------------------------------------------------------
# OAuth flow for adding a non-primary account
# ---------------------------------------------------------------------------

class _AuthResult:
    def __init__(self) -> None:
        self.code: Optional[str] = None
        self.error: Optional[str] = None
        self.done = threading.Event()


class _CallbackHandler(BaseHTTPRequestHandler):
    result: _AuthResult = None
    _lock = threading.Lock()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        code = qs.get("code", [""])[0]
        error = qs.get("error", [""])[0]
        with self._lock:
            if not self.result.done.is_set():
                if code:
                    self.result.code = code
                elif error:
                    self.result.error = error
                self.result.done.set()
        body = (b"<html><body><h2>Authorization received! You can close this tab.</h2></body></html>"
                if code else b"<html><body><h2>Authorization error</h2></body></html>")
        self.send_response(200 if code else 400)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _run_oauth(account_id: str, port: int = 8766) -> Dict[str, Any]:
    """Same-process OAuth flow to add a new Google account."""
    from google_auth_oauthlib.flow import Flow

    if not api.CLIENT_SECRET_PATH.exists():
        return {"ok": False, "error": "No google_client_secret.json found. Run the google-workspace setup first."}

    redirect_uri = f"http://localhost:{port}/"
    flow = Flow.from_client_secrets_file(
        str(api.CLIENT_SECRET_PATH),
        scopes=api.SCOPES,
        redirect_uri=redirect_uri,
        autogenerate_code_verifier=True,
    )
    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")

    result = _AuthResult()
    _CallbackHandler.result = result
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), _CallbackHandler)
    except OSError as exc:
        return {"ok": False, "error": f"Could not bind port {port}: {exc}"}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    print("\n" + "=" * 60)
    print("  Google Account Authorization")
    print("=" * 60)
    print("  A browser window will open. Sign in and click 'Allow'.\n")
    print(f"    {auth_url}\n")
    try:
        webbrowser.open(auth_url)
    except Exception:
        pass

    if not result.done.wait(300):
        httpd.shutdown()
        return {"ok": False, "error": "Timed out waiting for authorization."}
    httpd.shutdown()

    if result.error:
        return {"ok": False, "error": f"Authorization error: {result.error}"}
    if not result.code:
        return {"ok": False, "error": "No authorization code received."}

    try:
        flow.fetch_token(code=result.code)
    except Exception as exc:
        return {"ok": False, "error": f"Token exchange failed: {exc}"}

    creds = flow.credentials
    token = {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or []),
    }
    # Store under the plugin's tokens file
    toks = api._load_tokens()
    toks[account_id] = token
    api._save_tokens(toks)
    return {"ok": True, "account_id": account_id}


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------


def _cmd_status(args) -> None:
    st = api.status()
    print("gmail-inbox plugin status")
    print("-------------------------")
    print(f"  Primary Google token : {'yes' if st['primary_connected'] else 'no'}")
    print(f"  Active account       : {st['active'] or '(none)'}")
    print(f"  Accounts             : {len(st['accounts'])}")
    _print_accounts({a['id']: a for a in st['accounts']}, st['active'])


def _cmd_accounts(args) -> None:
    action = getattr(args, "acc_cmd", None) or "list"
    if action == "list":
        st = api.status()
        _print_accounts({a['id']: a for a in st['accounts']}, st['active'])
        return
    if action == "switch":
        target = getattr(args, "account", "")
        accs = api.accounts()
        key = target.strip().lower()
        aid = key if key in accs else next(
            (a for a, acc in accs.items()
             if (acc.get("name") or "").lower() == key
             or (acc.get("email") or "").lower() == key), "")
        if not aid:
            print(f"Account '{target}' not found.")
            return
        if api.set_active_account(aid):
            print(f"Switched active account to {aid}.")
        else:
            print(f"Could not switch to '{target}'.")
        return
    if action == "remove":
        target = getattr(args, "account", "")
        accs = api.accounts()
        key = target.strip().lower()
        aid = key if key in accs else next(
            (a for a, acc in accs.items()
             if (acc.get("name") or "").lower() == key
             or (acc.get("email") or "").lower() == key), "")
        if not aid:
            print(f"Account '{target}' not found.")
            return
        if api.remove_account(aid):
            print(f"Removed account {aid}.")
        else:
            print(f"Could not remove '{target}'.")
        return
    print("Usage: hermes gmail-inbox accounts [list|switch <id>|remove <id>]")


def _cmd_auth(args) -> None:
    account_id = getattr(args, "account", "") or "primary"
    if account_id == "primary":
        # Reuse the existing Hermes Google token if present
        if api.has_primary_token():
            try:
                info = api.ensure_primary()
                print(f"Primary account ready: {info.get('email') or info.get('name')}")
                return
            except Exception as exc:
                print(f"Could not register primary: {exc}")
                return
        print("No primary token found. Run the google-workspace setup first, or add a named account:")
        print("  hermes gmail-inbox auth <account_id>")
        return
    result = _run_oauth(account_id)
    if not result.get("ok"):
        print(f"Auth failed: {result.get('error')}")
        return
    try:
        info = api.discover_account(account_id)
        print(f"Connected account: {info['email']}")
    except Exception as exc:
        print(f"Connected, but profile fetch failed: {exc}")


def _cmd_categorize(args) -> None:
    query = getattr(args, "query", "") or "in:inbox"
    max_results = getattr(args, "max", 500)
    account = getattr(args, "account", "")
    dry = getattr(args, "dry_run", False)
    try:
        result = api.categorize(account_arg=account, query=query,
                                max_results=max_results, dry_run=dry)
    except Exception as exc:
        print(f"Error: {exc}")
        return
    print(f"Account: {result['account']}  scanned={result['scanned']} "
          f"labeled={result['labeled']} uncategorized={result['uncategorized']}")
    if result.get("dry_run"):
        print("  (dry run — nothing applied)")
    for label, n in sorted(result["by_label"].items(), key=lambda x: -x[1]):
        print(f"  {label:<24} {n}")


def _cmd_labels(args) -> None:
    try:
        labels = api.list_labels(getattr(args, "account", ""))
    except Exception as exc:
        print(f"Error: {exc}")
        return
    _print_labels(labels)


def _cmd_unsubscribe(args) -> None:
    mid = getattr(args, "message_id", "")
    if not mid:
        print("Usage: hermes gmail-inbox unsubscribe <message_id> [--confirm] [--method auto|oneclick|mailto]")
        return
    confirm = getattr(args, "confirm", False)
    method = getattr(args, "method", "auto")
    try:
        result = api.unsubscribe(account_arg=getattr(args, "account", ""),
                                 message_id=mid, method=method, confirm=not confirm)
    except Exception as exc:
        print(f"Error: {exc}")
        return
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result.get("confirmed"):
        print("\nRe-run with --confirm to actually unsubscribe.")


def _cmd_catchup(args) -> None:
    since = getattr(args, "since", "")
    max_results = getattr(args, "max", 200)
    dry = getattr(args, "dry_run", False)
    try:
        result = api.catchup(account_arg=getattr(args, "account", ""),
                             since=since, max_results=max_results,
                             mark_read=not dry, dry_run=dry)
    except Exception as exc:
        print(f"Error: {exc}")
        return
    print(f"Account: {result['account']}  since={result['since_used']}  "
          f"count={result['count']}")
    if dry:
        print("  (dry run — nothing marked read)")
    else:
        print(f"  marked_read={result['marked_read']}")
    for m in result.get("messages", []):
        print(f"  {m['from'][:35]:<37} | {m['subject'][:45]} | {m['date'][:16]}")
    if not dry and not result.get("messages"):
        print("  (no unread mail since last catchup)")


# ---------------------------------------------------------------------------
# argparse setup
# ---------------------------------------------------------------------------


def _setup_argparse(subparser) -> None:
    subs = subparser.add_subparsers(dest="gmail_cmd")

    p_st = subs.add_parser("status", help="Show plugin + account status")
    p_st.set_defaults(func=_cmd_status)

    p_acc = subs.add_parser("accounts", help="List, switch, or remove accounts")
    acc_subs = p_acc.add_subparsers(dest="acc_cmd")
    acc_subs.add_parser("list", help="List accounts").set_defaults(func=_cmd_accounts)
    p_sw = acc_subs.add_parser("switch", help="Switch active account")
    p_sw.add_argument("account")
    p_sw.set_defaults(func=_cmd_accounts)
    p_rm = acc_subs.add_parser("remove", help="Remove an account")
    p_rm.add_argument("account")
    p_rm.set_defaults(func=_cmd_accounts)
    p_acc.set_defaults(func=_cmd_accounts)

    p_auth = subs.add_parser("auth", help="Connect an account (primary or named)")
    p_auth.add_argument("account", nargs="?", default="primary")
    p_auth.set_defaults(func=_cmd_auth)

    p_cat = subs.add_parser("categorize", help="Categorize inbox by sender")
    p_cat.add_argument("--query", default="in:inbox")
    p_cat.add_argument("--max", type=int, default=500)
    p_cat.add_argument("--account", default="")
    p_cat.add_argument("--dry-run", action="store_true", dest="dry_run")
    p_cat.set_defaults(func=_cmd_categorize)

    p_lab = subs.add_parser("labels", help="List Gmail labels")
    p_lab.add_argument("--account", default="")
    p_lab.set_defaults(func=_cmd_labels)

    p_catchup = subs.add_parser("catchup", help="Read unread mail since last catchup, mark as read")
    p_catchup.add_argument("--since", default="", help="Catch up from this time ('7 days', ISO date)")
    p_catchup.add_argument("--max", type=int, default=200)
    p_catchup.add_argument("--dry-run", action="store_true", dest="dry_run")
    p_catchup.add_argument("--account", default="")
    p_catchup.set_defaults(func=_cmd_catchup)

    p_unsub = subs.add_parser("unsubscribe", help="Unsubscribe from a mailing list")
    p_unsub.add_argument("message_id")
    p_unsub.add_argument("--confirm", action="store_true")
    p_unsub.add_argument("--method", default="auto", choices=["auto", "oneclick", "mailto"])
    p_unsub.add_argument("--account", default="")
    p_unsub.set_defaults(func=_cmd_unsubscribe)

    subparser.set_defaults(func=_cmd_status)
