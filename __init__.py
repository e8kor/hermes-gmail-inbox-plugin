"""gmail-inbox plugin — registration.

Wires tool schemas to handlers, registers the slash command, the CLI
subcommand tree, and a session-start hook that nudges the user to connect
if the primary Google token is present but not yet registered.
"""
from __future__ import annotations

import logging

from . import api, cli, schemas, slash, tools

logger = logging.getLogger(__name__)


def _on_session_start(session_id: str = "", **kwargs):
    """Observer hook — no injection. Logs a hint if setup is incomplete."""
    try:
        if api.has_primary_token() and "primary" not in api.accounts():
            logger.info(
                "gmail-inbox plugin: primary Google token present but not registered. "
                "Run 'hermes gmail-inbox auth' to connect."
            )
    except Exception:
        pass


def register(ctx) -> None:
    # Tools
    ctx.register_tool(
        name="gmail_status", toolset="gmail",
        schema=schemas.GMAIL_STATUS, handler=tools.gmail_status,
        check_fn=api.has_credentials,
    )
    ctx.register_tool(
        name="gmail_categorize", toolset="gmail",
        schema=schemas.GMAIL_CATEGORIZE, handler=tools.gmail_categorize,
        check_fn=api.has_credentials,
    )
    ctx.register_tool(
        name="gmail_unsubscribe", toolset="gmail",
        schema=schemas.GMAIL_UNSUBSCRIBE, handler=tools.gmail_unsubscribe,
        check_fn=api.has_credentials,
    )
    ctx.register_tool(
        name="gmail_accounts", toolset="gmail",
        schema=schemas.GMAIL_ACCOUNTS, handler=tools.gmail_accounts,
        check_fn=api.has_credentials,
    )
    ctx.register_tool(
        name="gmail_labels", toolset="gmail",
        schema=schemas.GMAIL_LABELS, handler=tools.gmail_labels,
        check_fn=api.has_credentials,
    )
    ctx.register_tool(
        name="gmail_label", toolset="gmail",
        schema=schemas.GMAIL_LABEL, handler=tools.gmail_label,
        check_fn=api.has_credentials,
    )
    ctx.register_tool(
        name="gmail_catchup", toolset="gmail",
        schema=schemas.GMAIL_CATCHUP, handler=tools.gmail_catchup,
        check_fn=api.has_credentials,
    )

    # Slash command
    ctx.register_command(
        "gmail",
        handler=lambda raw: slash._handle(raw, ctx=ctx),
        description="Categorize, triage, and manage your Gmail inbox.",
        args_hint="<status|accounts|categorize|labels|unsubscribe>",
    )

    # CLI subcommand tree
    ctx.register_cli_command(
        name="gmail-inbox",
        help="Manage Gmail inbox (accounts, categorize, labels, unsubscribe)",
        setup_fn=cli._setup_argparse,
        handler_fn=None,
    )

    # Session-start observer hook
    ctx.register_hook("on_session_start", _on_session_start)

    logger.info("gmail-inbox plugin registered (tools, /gmail, hermes gmail-inbox).")
