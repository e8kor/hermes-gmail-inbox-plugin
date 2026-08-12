"""Gmail API layer for the gmail-inbox plugin.

Handles Google OAuth token loading (reusing the existing Hermes Google token
as the primary account), per-account token storage for multi-account support,
Gmail message/label operations, sender-based categorization, and
List-Unsubscribe parsing + one-click unsubscribe.

All functions return plain dicts and raise GmailError on failure; tool
handlers convert these to JSON strings.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

_lock = threading.RLock()


class GmailError(Exception):
    pass


# ---------------------------------------------------------------------------
# Paths / home
# ---------------------------------------------------------------------------


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))


def data_dir() -> Path:
    d = _home() / "gmail-inbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_path() -> Path:
    return data_dir() / "store.json"


def tokens_path() -> Path:
    return data_dir() / "tokens.json"


# The primary account reuses the Hermes-wide Google token (from the
# google-workspace skill setup). Additional accounts store their own tokens
# in the plugin's tokens.json.
PRIMARY_TOKEN_PATH = _home() / "google_token.json"
CLIENT_SECRET_PATH = _home() / "google_client_secret.json"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",
]


# ---------------------------------------------------------------------------
# Store (accounts, active account, settings)
# ---------------------------------------------------------------------------

_DEFAULT_STORE: Dict[str, Any] = {
    "accounts": {},   # account_id -> {name, email, type, is_primary}
    "active": "",     # active account_id
    "settings": {},   # categorization rules / preferences
    "seq": 0,
}


def _load_store() -> Dict[str, Any]:
    p = store_path()
    if not p.exists():
        return json.loads(json.dumps(_DEFAULT_STORE))
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        logger.warning("gmail-inbox store unreadable (%s); starting fresh", exc)
        return json.loads(json.dumps(_DEFAULT_STORE))
    for key, default in _DEFAULT_STORE.items():
        data.setdefault(key, default)
    return data


def _save_store(data: Dict[str, Any]) -> None:
    p = store_path()
    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, p)


def _load_tokens() -> Dict[str, Any]:
    p = tokens_path()
    if not p.exists():
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_tokens(tokens: Dict[str, Any]) -> None:
    p = tokens_path()
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(tokens, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def accounts() -> Dict[str, Any]:
    with _lock:
        return _load_store().get("accounts", {})


def active_account_id() -> str:
    with _lock:
        return _load_store().get("active", "")


def set_active_account(account_id: str) -> bool:
    with _lock:
        data = _load_store()
        if account_id not in data["accounts"]:
            return False
        data["active"] = account_id
        _save_store(data)
        return True


def upsert_account(account_id: str, fields: Dict[str, Any]) -> None:
    with _lock:
        data = _load_store()
        data["accounts"][account_id] = {**data["accounts"].get(account_id, {}), **fields}
        if not data["active"]:
            data["active"] = account_id
        _save_store(data)


def remove_account(account_id: str) -> bool:
    with _lock:
        data = _load_store()
        if account_id not in data["accounts"]:
            return False
        del data["accounts"][account_id]
        if data["active"] == account_id:
            data["active"] = next(iter(data["accounts"]), "")
        _save_store(data)
        # also drop its tokens
        toks = _load_tokens()
        if account_id in toks:
            del toks[account_id]
            _save_tokens(toks)
        return True


def get_settings() -> Dict[str, Any]:
    with _lock:
        return _load_store().get("settings", {})


def update_settings(fields: Dict[str, Any]) -> None:
    with _lock:
        data = _load_store()
        data["settings"] = {**data.get("settings", {}), **fields}
        _save_store(data)


# ---------------------------------------------------------------------------
# Credentials / token resolution
# ---------------------------------------------------------------------------


def has_primary_token() -> bool:
    return PRIMARY_TOKEN_PATH.exists()


def has_credentials() -> bool:
    """True if we can reach at least one account (primary token or a stored one)."""
    if has_primary_token():
        return True
    return bool(_load_tokens())


def _token_for(account_id: str) -> Optional[Dict[str, Any]]:
    """Return the token dict for an account, or None."""
    if not account_id or account_id == "primary":
        if has_primary_token():
            try:
                return json.loads(PRIMARY_TOKEN_PATH.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None
    return _load_tokens().get(account_id)


def _resolve_account(account_arg: str) -> str:
    """Resolve an account name/id to a store account_id. Defaults to active."""
    accs = accounts()
    if not account_arg:
        active = active_account_id()
        if active:
            return active
        # fall back to primary
        return "primary" if has_primary_token() else ""
    key = account_arg.strip().lower()
    if key in accs:
        return key
    if key in ("primary", "default", "main"):
        return "primary" if has_primary_token() else ""
    for aid, acc in accs.items():
        if (acc.get("name") or "").lower() == key or (acc.get("email") or "").lower() == key:
            return aid
    return ""


def _build_service(account_id: str):
    """Build a Gmail API service for the given account."""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    token = _token_for(account_id)
    if not token:
        raise GmailError(
            f"No token for account '{account_id}'. Run 'hermes gmail-inbox auth' "
            "or connect the primary account first."
        )
    creds = Credentials.from_authorized_user_info(token)
    return build("gmail", "v1", credentials=creds, static_discovery=False)


def _service(account_arg: str = ""):
    """Resolve account and return (service, account_id)."""
    aid = _resolve_account(account_arg)
    if not aid:
        raise GmailError("No account available. Run 'hermes gmail-inbox auth' to connect.")
    return _build_service(aid), aid


# ---------------------------------------------------------------------------
# Account discovery
# ---------------------------------------------------------------------------


def discover_account(account_id: str) -> Dict[str, Any]:
    """Fetch the profile email for an account and persist it."""
    svc = _build_service(account_id)
    try:
        prof = svc.users().getProfile(userId="me").execute()
    except Exception as exc:
        raise GmailError(f"Could not fetch profile: {exc}")
    email = prof.get("emailAddress", "")
    name = email.split("@")[0] if email else account_id
    upsert_account(account_id, {
        "name": name,
        "email": email,
        "type": "google",
        "is_primary": account_id == "primary",
    })
    return {"account_id": account_id, "email": email, "name": name}


def ensure_primary() -> Dict[str, Any]:
    """Ensure the primary account (reusing the Hermes Google token) is registered."""
    if not has_primary_token():
        raise GmailError(
            "No primary Google token found. Run the google-workspace setup first "
            "(hermes google setup) or add an account via 'hermes gmail-inbox auth'."
        )
    accs = accounts()
    if "primary" not in accs:
        return discover_account("primary")
    return {"account_id": "primary", "email": accs["primary"].get("email", ""),
            "name": accs["primary"].get("name", "")}


# ---------------------------------------------------------------------------
# Categorization rules
# ---------------------------------------------------------------------------

# Default sender-domain -> label mapping. Users can override via settings.
DEFAULT_RULES: Dict[str, List[str]] = {
    "Online Stores": [
        "morele.net", "allegro.pl", "allegromail.pl", "peperone", "restaumatic.com",
        "wkruk.pl", "mi-home.pl", "amazon.pl", "ceneo.pl", "zalando.pl",
        "luxury-denim.com", "e3d-online.com", "prusa3d.com", "muscle-zone.pl",
        "goodgame.ru", "dotpay.pl", "payu.com", "paypal.pl", "fondy.eu",
        "booking.com", "paczkomaty.pl", "dhl.com", "uber.com", "ryanair.com",
        "blablacar.com", "blinkee.city", "dlf.pl", "kickstarter.com",
    ],
    "News": [
        "medium.com", "peterattiamd.com", "corp-agency.com", "habr.com", "infoq.com",
    ],
    "Geek News": [
        "haskellweekly.news", "playmagnus.com", "storj.io", "ultraleap.com",
        "lwks.com", "jfrog.com", "duetdisplay.com", "topcoder.com", "almworks.com",
        "typeville.io", "bloodhunt.com", "rockstargames.com", "steampowered.com",
        "mail.oculus.com", "sharkmob.com",
    ],
    "Online Education": [
        "coursera.org", "stepik.org", "intuit.ru", "m.mail.coursera.org",
    ],
    "Github": ["github.com"],
    "Social Networks": [
        "twitter.com", "linkedin.com", "meetup.com", "soundcloud.com", "youtube.com",
        "patreon.com", "e.change.org",
    ],
    "Advertisement": [
        "nordvpn.com", "nordaccount.com", "promocjeplay.pl", "upc.pl", "audible.com",
        "email.apple.com", "squash4you.pl", "reservise.com", "booksy.com",
        "mail.free-now.com",
    ],
    "Job Propositions": ["thehire.pl", "hrprime.ru", "softprom.com"],
    "Scala User Group": ["softwaremill.com"],
    "Notes": ["notion.so"],
}


def _rules() -> Dict[str, List[str]]:
    s = get_settings()
    return s.get("rules") or DEFAULT_RULES


def classify_sender(sender: str) -> Optional[str]:
    """Return the label name for a sender, or None."""
    s = (sender or "").lower()
    for label, domains in _rules().items():
        for d in domains:
            if d in s:
                return label
    return None


def _label_id_for(svc, label_name: str) -> Optional[str]:
    """Find a Gmail label id by name (case-insensitive). Create if missing."""
    labels = svc.users().labels().list(userId="me").execute().get("labels", [])
    for l in labels:
        if l.get("name", "").lower() == label_name.lower():
            return l["id"]
    # create it
    try:
        created = svc.users().labels().create(
            userId="me", body={"name": label_name, "labelListVisibility": "labelShow",
                                "messageListVisibility": "show"}
        ).execute()
        return created["id"]
    except Exception as exc:
        logger.warning("gmail-inbox: could not create label %s: %s", label_name, exc)
        return None


# ---------------------------------------------------------------------------
# Categorize
# ---------------------------------------------------------------------------


def categorize(account_arg: str = "", query: str = "in:inbox", max_results: int = 500,
               dry_run: bool = False) -> Dict[str, Any]:
    """Apply category labels to messages matching *query*.

    Additive only — never archives or deletes. Returns a summary.
    """
    svc, aid = _service(account_arg)
    # Resolve label names -> ids once
    label_ids = {}
    for name in _rules():
        lid = _label_id_for(svc, name)
        if lid:
            label_ids[name] = lid

    # Page through matching messages
    ids = []
    tok = None
    while len(ids) < max_results:
        r = svc.users().messages().list(
            userId="me", q=query, maxResults=min(500, max_results - len(ids)),
            pageToken=tok,
        ).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        tok = r.get("nextPageToken")
        if not tok:
            break

    # Fetch sender for each message (metadata only) and classify
    counts = {}
    to_apply = {}  # label_id -> [message ids]
    uncategorized = 0
    for mid in ids:
        try:
            m = svc.users().messages().get(
                userId="me", id=mid, format="metadata",
                metadataHeaders=["From"],
            ).execute()
        except Exception:
            continue
        sender = ""
        for h in m.get("payload", {}).get("headers", []):
            if h.get("name") == "From":
                sender = h.get("value", "")
                break
        label = classify_sender(sender)
        if label and label in label_ids:
            counts[label] = counts.get(label, 0) + 1
            to_apply.setdefault(label_ids[label], []).append(mid)
        else:
            uncategorized += 1

    if not dry_run:
        for lid, mids in to_apply.items():
            for i in range(0, len(mids), 1000):
                svc.users().messages().batchModify(
                    userId="me", body={"ids": mids[i:i + 1000], "addLabelIds": [lid]}
                ).execute()

    return {
        "account": aid,
        "scanned": len(ids),
        "labeled": sum(counts.values()),
        "uncategorized": uncategorized,
        "by_label": counts,
        "dry_run": dry_run,
    }


# ---------------------------------------------------------------------------
# Unsubscribe
# ---------------------------------------------------------------------------


def _parse_list_unsubscribe(header: str) -> List[str]:
    """Parse a List-Unsubscribe header into a list of URLs (http/https/mailto)."""
    urls = []
    # Header may contain multiple <url> entries separated by commas.
    for m in re.finditer(r"<([^>]+)>", header or ""):
        url = m.group(1).strip()
        if url.startswith(("http://", "https://", "mailto:")):
            urls.append(url)
    return urls


def _one_click_url(header: str) -> Optional[str]:
    """Return the one-click unsubscribe URL (List-Unsubscribe-Post) if present."""
    # The one-click URL is the first http(s) URL in List-Unsubscribe when
    # List-Unsubscribe-Post: List-Unsubscribe=One-Click is present.
    for m in re.finditer(r"<([^>]+)>", header or ""):
        url = m.group(1).strip()
        if url.startswith(("http://", "https://")):
            return url
    return None


def get_unsubscribe_info(account_arg: str, message_id: str) -> Dict[str, Any]:
    """Return unsubscribe options for a message (one-click URL, mailto, sender)."""
    svc, aid = _service(account_arg)
    m = svc.users().messages().get(
        userId="me", id=message_id, format="metadata",
        metadataHeaders=["From", "List-Unsubscribe", "List-Unsubscribe-Post"],
    ).execute()
    headers = {}
    for h in m.get("payload", {}).get("headers", []):
        headers[h.get("name", "")] = h.get("value", "")
    sender = headers.get("From", "")
    lu = headers.get("List-Unsubscribe", "")
    lup = headers.get("List-Unsubscribe-Post", "")
    urls = _parse_list_unsubscribe(lu)
    one_click = None
    if "One-Click" in lup:
        one_click = _one_click_url(lu)
    mailto = next((u for u in urls if u.startswith("mailto:")), None)
    return {
        "account": aid,
        "message_id": message_id,
        "sender": sender,
        "has_list_unsubscribe": bool(lu),
        "one_click_url": one_click,
        "mailto": mailto,
        "urls": urls,
    }


def unsubscribe(account_arg: str, message_id: str, method: str = "auto",
                confirm: bool = True) -> Dict[str, Any]:
    """Unsubscribe from a message's mailing list.

    method: 'auto' (prefer one-click, else mailto), 'oneclick', 'mailto'.
    confirm: if True, only returns the plan without executing (caller must
    re-invoke with confirm=False to actually send).
    """
    info = get_unsubscribe_info(account_arg, message_id)
    if not info["has_list_unsubscribe"]:
        raise GmailError(
            f"Message {message_id} has no List-Unsubscribe header — cannot auto-unsubscribe. "
            "You may need to unsubscribe manually on the sender's site."
        )

    chosen = None
    if method == "oneclick":
        if not info["one_click_url"]:
            raise GmailError("This message has no one-click unsubscribe URL.")
        chosen = ("oneclick", info["one_click_url"])
    elif method == "mailto":
        if not info["mailto"]:
            raise GmailError("This message has no mailto unsubscribe address.")
        chosen = ("mailto", info["mailto"])
    else:  # auto
        if info["one_click_url"]:
            chosen = ("oneclick", info["one_click_url"])
        elif info["mailto"]:
            chosen = ("mailto", info["mailto"])
        else:
            raise GmailError("No usable unsubscribe method found.")

    if confirm:
        return {
            "account": info["account"],
            "message_id": message_id,
            "sender": info["sender"],
            "method": chosen[0],
            "target": chosen[1],
            "confirmed": False,
            "message": "Ready to unsubscribe. Re-run with confirm=true to execute.",
        }

    # Execute
    import requests
    method_name, target = chosen
    if method_name == "oneclick":
        try:
            resp = requests.post(target, timeout=30,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
            ok = resp.status_code < 400
            detail = f"HTTP {resp.status_code}"
        except Exception as exc:
            ok = False
            detail = str(exc)
    else:  # mailto — build a mailto link; actual send requires user action
        ok = True
        detail = f"mailto: {target} (open in mail client to send)"

    return {
        "account": info["account"],
        "message_id": message_id,
        "sender": info["sender"],
        "method": method_name,
        "target": target,
        "confirmed": True,
        "success": ok,
        "detail": detail,
    }


# ---------------------------------------------------------------------------
# Labels / status
# ---------------------------------------------------------------------------


def list_labels(account_arg: str = "") -> List[Dict[str, Any]]:
    svc, aid = _service(account_arg)
    labels = svc.users().labels().list(userId="me").execute().get("labels", [])
    out = []
    for l in labels:
        out.append({
            "id": l["id"],
            "name": l.get("name", l["id"]),
            "type": l.get("type", "user"),
            "messages": l.get("messagesTotal", 0),
        })
    return out


def _message_unsub_info(hdrs: Dict[str, str]) -> Dict[str, Any]:
    """Determine the usable unsubscribe method from a message's headers.

    Mirrors the safety rules in ``unsubscribe``: only one-click (RFC 8058) or
    mailto are usable; a bare URL without the One-Click header is refused.
    """
    lu = hdrs.get("List-Unsubscribe", "")
    lup = hdrs.get("List-Unsubscribe-Post", "")
    urls = _parse_list_unsubscribe(lu)
    mailto = next((u for u in urls if u.startswith("mailto:")), None)
    one_click = None
    if "One-Click" in lup:
        for u in urls:
            if u.startswith(("http://", "https://")):
                one_click = u
                break
    method = "none"
    if one_click:
        method = "oneclick"
    elif mailto:
        method = "mailto"
    return {"has_list_unsubscribe": bool(lu), "one_click_url": one_click,
            "mailto": mailto, "method": method}


def fetch_messages(account_arg: str = "", query: str = "in:inbox",
                   max_results: int = 50, include_snippet: bool = True,
                   include_unsub: bool = False) -> List[Dict[str, Any]]:
    """Fetch message metadata (id, from, subject, date, snippet) for a query.

    Used by the AI categorize loop to classify content-aware. If
    ``include_unsub`` is True, also includes unsubscribe capability so an AI
    stage can decide which messages can actually be opted out of.
    """
    svc, aid = _service(account_arg)
    ids = []
    tok = None
    while len(ids) < max_results:
        r = svc.users().messages().list(
            userId="me", q=query, maxResults=min(100, max_results - len(ids)),
            pageToken=tok,
        ).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        tok = r.get("nextPageToken")
        if not tok:
            break
    headers = ["From", "Subject", "Date"]
    if include_unsub:
        headers += ["List-Unsubscribe", "List-Unsubscribe-Post"]
    out = []
    for mid in ids:
        try:
            m = svc.users().messages().get(
                userId="me", id=mid, format="metadata",
                metadataHeaders=headers,
            ).execute()
        except Exception:
            continue
        hdrs = {h.get("name", ""): h.get("value", "") for h in m.get("payload", {}).get("headers", [])}
        item = {
            "id": mid,
            "from": hdrs.get("From", ""),
            "subject": hdrs.get("Subject", ""),
            "date": hdrs.get("Date", ""),
            "snippet": (m.get("snippet", "") if include_snippet else ""),
            "labels": [l for l in m.get("labelIds", [])],
        }
        if include_unsub:
            item["unsub"] = _message_unsub_info(hdrs)
        out.append(item)
    return out


def apply_label(account_arg: str, message_ids: List[str], label_name: str) -> Dict[str, Any]:
    """Apply a named label (creating it if needed) to specific message ids.

    Additive only — never archives or deletes.
    """
    svc, aid = _service(account_arg)
    lid = _label_id_for(svc, label_name)
    if not lid:
        raise GmailError(f"Could not resolve or create label '{label_name}'.")
    for i in range(0, len(message_ids), 1000):
        svc.users().messages().batchModify(
            userId="me", body={"ids": message_ids[i:i + 1000], "addLabelIds": [lid]}
        ).execute()
    return {"account": aid, "label": label_name, "label_id": lid, "applied": len(message_ids)}


# ---------------------------------------------------------------------------
# Catch-up: read unread mail since last catchup (or a given time), then mark read
# ---------------------------------------------------------------------------

def _last_catchup_key(account_id: str) -> str:
    return f"last_catchup_{account_id}"


def _parse_arg_time(arg: str) -> Optional[float]:
    """Parse a user-provided time (ISO date/datetime, 'N days', 'N hours') to epoch seconds."""
    arg = (arg or "").strip()
    if not arg:
        return None
    low = arg.lower()
    # 'N days' / 'N hours' / 'N weeks' / 'N minutes'
    for unit, secs in (("days", 86400), ("day", 86400), ("hours", 3600),
                       ("hour", 3600), ("weeks", 604800), ("week", 604800),
                       ("minutes", 60), ("minute", 60), ("min", 60)):
        if low.endswith(unit):
            try:
                n = int(low[: -len(unit)].strip())
                return time.time() - n * secs
            except ValueError:
                return None
    # ISO datetime / date
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            from datetime import datetime
            return datetime.strptime(arg, fmt).timestamp()
        except ValueError:
            continue
    return None


def catchup(account_arg: str = "", since: str = "", max_results: int = 200,
            mark_read: bool = True, dry_run: bool = False) -> Dict[str, Any]:
    """Read unread mail received since the last catchup (or *since*), then mark read.

    - *since*: if provided, use that time ('7 days', '2026-08-01', ISO datetime).
      Otherwise use the stored last-catchup timestamp for the account (or all
      unread if none).
    - Returns the message list (from, subject, date, snippet) and the count.
    - Marks messages read (removes UNREAD) unless *dry_run*.
    - Persists the new last-catchup timestamp so the next run picks up only newer mail.
    """
    svc, aid = _service(account_arg)
    settings = get_settings()
    key = _last_catchup_key(aid)

    # Determine the since-timestamp.
    since_ts = _parse_arg_time(since)
    if since_ts is None and since.strip():
        raise GmailError(f"Could not parse time: '{since}'. Use ISO (2026-08-01) or '7 days'.")
    query_parts = ["in:inbox", "is:unread"]
    if since_ts is not None:
        # Gmail uses 'after:YYYY/MM/DD' for dates; use a seconds-based epoch filter.
        from datetime import datetime, timezone
        iso = datetime.fromtimestamp(since_ts, timezone.utc).strftime("%Y/%m/%d")
        query_parts.append(f"after:{iso}")
    else:
        stored = settings.get(key)
        if stored:
            from datetime import datetime, timezone
            iso = datetime.fromtimestamp(stored, timezone.utc).strftime("%Y/%m/%d")
            query_parts.append(f"after:{iso}")
    query = " ".join(query_parts)

    # Fetch unread messages (metadata + snippet).
    messages = fetch_messages(account_arg=aid, query=query,
                              max_results=max_results, include_snippet=True)

    # Mark read (remove UNREAD) if requested and not a dry run.
    if messages and mark_read and not dry_run:
        ids = [m["id"] for m in messages]
        for i in range(0, len(ids), 1000):
            svc.users().messages().batchModify(
                userId="me", body={"ids": ids[i:i + 1000], "removeLabelIds": ["UNREAD"]}
            ).execute()

    # Persist the catch-up time (now), so next run only sees newer mail.
    if not dry_run:
        update_settings({key: time.time()})

    out = [{
        "id": m["id"],
        "from": m.get("from", ""),
        "subject": m.get("subject", ""),
        "date": m.get("date", ""),
        "snippet": m.get("snippet", ""),
    } for m in messages]

    return {
        "account": aid,
        "since_used": _fmt_epoch(since_ts if since_ts is not None else settings.get(key)),
        "count": len(out),
        "marked_read": bool(messages) and mark_read and not dry_run,
        "dry_run": dry_run,
        "messages": out,
    }


def _fmt_epoch(ts: Optional[float]) -> str:
    if not ts:
        return "(all unread)"
    try:
        from datetime import datetime, timezone
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        return str(ts)


def status(account_arg: str = "") -> Dict[str, Any]:
    """Return plugin + account status."""
    accs = accounts()
    active = active_account_id()
    out = {
        "primary_connected": has_primary_token(),
        "accounts": [],
        "active": active,
    }
    for aid, acc in accs.items():
        out["accounts"].append({
            "id": aid,
            "name": acc.get("name", ""),
            "email": acc.get("email", ""),
            "is_primary": acc.get("is_primary", False),
            "active": aid == active,
        })
    if not accs and has_primary_token():
        out["accounts"].append({"id": "primary", "name": "primary", "email": "",
                                "is_primary": True, "active": True})
    return out
