"""Tool schemas — what the LLM sees for the gmail-inbox plugin."""

GMAIL_STATUS = {
    "name": "gmail_status",
    "description": (
        "Show the gmail-inbox plugin status: which Google accounts are connected, "
        "which is active, and whether the primary account is set up. Use when the "
        "user asks about Gmail plugin health or what account is active."
    ),
    "parameters": {
        "type": "object",
        "properties": {},
    },
}

GMAIL_CATEGORIZE = {
    "name": "gmail_categorize",
    "description": (
        "Categorize Gmail messages by applying category labels based on the sender. "
        "Additive only — never archives or deletes. Use when the user wants to sort, "
        "categorize, or label their inbox. Optionally pass a Gmail search query "
        "(e.g. 'in:inbox newer_than:7d') and a max message count. Use dry_run=true to "
        "preview what would be labeled without changing anything."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Gmail search query to scope categorization. Default 'in:inbox'.",
            },
            "max_results": {
                "type": "integer",
                "description": "Max messages to scan. Default 500.",
            },
            "account": {
                "type": "string",
                "description": "Account id/name/email to operate on. Defaults to active account.",
            },
            "dry_run": {
                "type": "boolean",
                "description": "If true, only preview the plan without applying labels.",
            },
        },
    },
}

GMAIL_UNSUBSCRIBE = {
    "name": "gmail_unsubscribe",
    "description": (
        "Unsubscribe from a mailing list via a specific Gmail message. Parses the "
        "message's List-Unsubscribe header and uses the one-click URL or mailto "
        "address. Use when the user wants to stop receiving newsletters or annoying "
        "shop emails. Provide the Gmail message id. With confirm=false it returns the "
        "plan without executing; with confirm=true it actually unsubscribes."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "message_id": {
                "type": "string",
                "description": "The Gmail message id to unsubscribe from.",
            },
            "method": {
                "type": "string",
                "enum": ["auto", "oneclick", "mailto"],
                "description": "Unsubscribe method. Default 'auto' (prefer one-click).",
            },
            "confirm": {
                "type": "boolean",
                "description": "If false, preview the plan. If true, execute the unsubscribe.",
            },
            "account": {
                "type": "string",
                "description": "Account id/name/email. Defaults to active account.",
            },
        },
        "required": ["message_id"],
    },
}

GMAIL_ACCOUNTS = {
    "name": "gmail_accounts",
    "description": (
        "Manage Gmail accounts for the plugin. Actions: 'list' (show connected accounts "
        "and which is active), 'switch' (set the active account by id/name/email), "
        "'add' (register a new account), 'remove' (disconnect an account). Use when the "
        "user wants to switch between multiple Google accounts or manage connections."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "switch", "add", "remove"],
                "description": "What to do with accounts.",
            },
            "account": {
                "type": "string",
                "description": "Account id/name/email (for switch/add/remove).",
            },
        },
        "required": ["action"],
    },
}

GMAIL_LABELS = {
    "name": "gmail_labels",
    "description": (
        "List the Gmail labels on the active account, with message counts. Use when the "
        "user wants to see what labels exist or how mail is categorized."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "account": {
                "type": "string",
                "description": "Account id/name/email. Defaults to active account.",
            },
        },
    },
}

GMAIL_LABEL = {
    "name": "gmail_label",
    "description": (
        "Apply a named Gmail label (creating it if needed) to specific message ids. "
        "Additive only — never archives or deletes. Use when you need to tag specific "
        "messages with a custom label, e.g. 'Joke Material' for hilarious spam."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "message_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "The Gmail message ids to label.",
            },
            "label": {
                "type": "string",
                "description": "The label name to apply (created if missing).",
            },
            "account": {
                "type": "string",
                "description": "Account id/name/email. Defaults to active account.",
            },
        },
        "required": ["message_ids", "label"],
    },
}

GMAIL_CATCHUP = {
    "name": "gmail_catchup",
    "description": (
        "Catch up on unread mail: read unread messages since the last catchup (or "
        "from a provided time), then mark them as read. Optionally pass a time to "
        "catch up from ('7 days', '2026-08-01', ISO datetime). Use dry_run=true to "
        "preview without marking read."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "since": {
                "type": "string",
                "description": "Catch up from this time ('7 days', '2026-08-01', ISO datetime). Defaults to last catchup.",
            },
            "max_results": {
                "type": "integer",
                "description": "Max messages to read. Default 200.",
            },
            "mark_read": {
                "type": "boolean",
                "description": "Whether to mark messages as read after showing them. Default true.",
            },
            "dry_run": {
                "type": "boolean",
                "description": "If true, preview without marking read or persisting the timestamp.",
            },
            "account": {
                "type": "string",
                "description": "Account id/name/email. Defaults to active account.",
            },
        },
    },
}
