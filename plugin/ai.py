"""AI categorization for the gmail-inbox plugin.

Uses the host-owned ``ctx.llm`` facade (``agent.plugin_llm.PluginLlm``) so the
plugin runs structured completions against the user's active model + auth
without its own provider keys — the same pattern as the LinkedIn plugin's
Critic+Judge article loop, applied to *classification*.

Loop per batch of messages:
1. **Classifier** proposes a category label (+ importance + a one-line reason)
   for each message, based on sender, subject, and snippet.
2. **Critic** reviews the classification for consistency, correctness, and
   missed signals, and returns a score + specific feedback.
3. **Judge** decides whether to *accept* or send it back for *revision*.
4. If *revise*, the critic's feedback is fed into the next pass.
5. Loop up to ``max_iterations``; the best accepted (or last) pass wins.

Labels are applied additively (never archive/delete). Messages flagged
``joke_material=True`` additionally get the 'Joke Material' label.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from . import api

logger = logging.getLogger(__name__)

# Label vocab the classifier may assign. Keep in sync with api.DEFAULT_RULES
# keys (plus 'No Action' for messages that need no category label).
LABEL_VOCAB = sorted(set(api.DEFAULT_RULES.keys()) | {"No Action"})

# Classifier output: one entry per message.
CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The Gmail message id."},
                    "label": {"type": "string", "enum": LABEL_VOCAB,
                              "description": "The category label to apply, or 'No Action'."},
                    "important": {"type": "boolean",
                                  "description": "True if this message needs the user's attention (real person, deadline, security, payment, job)."},
                    "joke_material": {"type": "boolean",
                                      "description": "True if this message (esp. spam) is genuinely hilarious/absurd and worth saving as joke material."},
                    "reason": {"type": "string",
                               "description": "One concise sentence explaining the classification."},
                },
                "required": ["id", "label", "important", "joke_material", "reason"],
            },
        },
    },
    "required": ["items"],
}

# Critic output: score + feedback.
CRITIC_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "description": "Classification quality 1-10."},
        "issues": {"type": "array", "items": {"type": "string"},
                   "description": "Specific misclassifications or missed signals to fix."},
        "feedback": {"type": "string",
                     "description": "Concrete guidance for the next classification pass."},
    },
    "required": ["score", "feedback"],
}

# Judge output: accept or revise.
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["accept", "revise"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict"],
}

DEFAULT_MAX_ITERATIONS = 2
ACCEPT_SCORE = 8


def _build_prompt(messages: List[Dict[str, Any]], feedback: str = "") -> str:
    prompt = (
        "You are classifying Gmail messages into categories. For each message, "
        "choose exactly ONE label from this vocabulary: "
        f"{', '.join(LABEL_VOCAB)}.\n"
        "Rules:\n"
        "- Use 'No Action' for personal mail, one-off senders, or messages that "
        "don't fit a category and don't need a label.\n"
        "- 'important' = true only for messages needing real attention: a real "
        "person asking something, a deadline, a security alert, a payment/order "
        "confirmation, or a job opportunity. NOT routine newsletters/promos.\n"
        "- 'joke_material' = true only for genuinely hilarious/absurd messages "
        "(ridiculous scam, absurd claim, funny subject). Default false.\n"
        "- Match each message id exactly.\n\n"
        "Messages (id | from | subject | snippet):\n"
    )
    for m in messages:
        prompt += (
            f"- {m['id']} | {m.get('from','')} | {m.get('subject','')} "
            f"| {m.get('snippet','')[:120]}\n"
        )
    if feedback:
        prompt += (
            f"\nA reviewer gave this feedback on your previous pass. "
            f"Fix these issues:\n{feedback}\n"
        )
    return prompt


def _classify_once(ctx, messages: List[Dict[str, Any]], feedback: str = "") -> Dict[str, Any]:
    try:
        result = ctx.llm.complete_structured(
            instructions=_build_prompt(messages, feedback),
            input=[{"type": "text", "text": _build_prompt(messages, feedback)}],
            json_schema=CLASSIFY_SCHEMA,
            schema_name="gmail_classify",
            purpose="gmail_ai_categorization",
        )
    except Exception as exc:
        logger.warning("gmail AI classify failed: %s", exc)
        return {"ok": False, "error": f"AI classification failed: {exc}"}

    parsed = getattr(result, "parsed", None)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "AI did not return structured classifications."}
    items = parsed.get("items")
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "AI returned no classified items."}

    # Map by id and drop unknowns
    by_id = {}
    for it in items:
        if isinstance(it, dict) and it.get("id"):
            by_id[str(it["id"])] = it
    return {"ok": True, "by_id": by_id}


def _criticize(ctx, messages: List[Dict[str, Any]], classifications: Dict[str, Any]) -> Dict[str, Any]:
    prompt = (
        "You are a strict email classification critic. Review the proposed "
        "labels below for correctness and consistency. Look for: wrong category, "
        "missed important alerts, missed joke material, over-labeling routine "
        "newsletters as important. Return a score (1-10) and specific feedback.\n\n"
        "Proposed classifications:\n"
    )
    for m in messages:
        c = classifications.get(m["id"], {})
        prompt += (
            f"- {m['id']} | {m.get('from','')} | {m.get('subject','')}\n"
            f"    -> label={c.get('label','?')} important={c.get('important',False)} "
            f"joke={c.get('joke_material',False)}\n"
        )
    try:
        result = ctx.llm.complete_structured(
            instructions=prompt,
            input=[{"type": "text", "text": prompt}],
            json_schema=CRITIC_SCHEMA,
            schema_name="gmail_critic",
            purpose="gmail_categorization_critique",
        )
    except Exception as exc:
        logger.warning("gmail critic failed: %s", exc)
        return {"ok": False, "error": f"Critic failed: {exc}"}
    parsed = getattr(result, "parsed", None)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "Critic did not return structured feedback."}
    return {
        "ok": True,
        "score": int(parsed.get("score", 0) or 0),
        "feedback": str(parsed.get("feedback", "")).strip(),
    }


def _judge(ctx, critique: Dict[str, Any]) -> Dict[str, Any]:
    prompt = (
        "You are the final judge for an email categorization pass. Decide "
        "whether the classification is good enough to apply (accept) or needs "
        "another revision pass (revise). Consider the critic's score and "
        f"feedback.\n\nCritic score: {critique.get('score')}/10\n"
        f"Critic feedback: {critique.get('feedback')}\n"
    )
    try:
        result = ctx.llm.complete_structured(
            instructions=prompt,
            input=[{"type": "text", "text": prompt}],
            json_schema=JUDGE_SCHEMA,
            schema_name="gmail_judge",
            purpose="gmail_categorization_judge",
        )
    except Exception as exc:
        logger.warning("gmail judge failed: %s", exc)
        return {"ok": False, "error": f"Judge failed: {exc}"}
    parsed = getattr(result, "parsed", None)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "Judge did not return a verdict."}
    return {"ok": True, "verdict": str(parsed.get("verdict", "revise")).lower(),
            "reason": str(parsed.get("reason", "")).strip()}


def categorize_ai(ctx, query: str = "in:inbox", max_results: int = 50,
                  account: str = "", max_iterations: int = DEFAULT_MAX_ITERATIONS) -> Dict[str, Any]:
    """Content-aware categorize via a Critic+Judge loop. Applies labels additively."""
    messages = api.fetch_messages(account_arg=account, query=query,
                                  max_results=max_results, include_snippet=True)
    if not messages:
        return {"ok": True, "message": "No messages matched.", "scanned": 0,
                "applied": 0, "by_label": {}}

    feedback = ""
    best = None
    best_score = -1
    final_score = 0
    verdict = "revise"

    for i in range(max_iterations):
        result = _classify_once(ctx, messages, feedback)
        if not result.get("ok"):
            return result
        by_id = result["by_id"]

        critique = _criticize(ctx, messages, by_id)
        if not critique.get("ok"):
            best = by_id
            break
        score = critique.get("score", 0)
        final_score = score
        if score > best_score:
            best_score = score
            best = by_id

        judge = _judge(ctx, critique)
        if not judge.get("ok"):
            best = by_id
            break
        verdict = judge.get("verdict", "revise")
        if verdict == "accept" or score >= ACCEPT_SCORE:
            best = by_id
            break
        feedback = critique.get("feedback", "")

    if best is None:
        return {"ok": False, "error": "No classifications produced."}

    # Apply labels additively
    applied = 0
    by_label = {}
    joke_ids = []
    for m in messages:
        c = best.get(m["id"], {})
        label = c.get("label", "No Action")
        if label and label != "No Action":
            api.apply_label(account, [m["id"]], label)
            applied += 1
            by_label[label] = by_label.get(label, 0) + 1
        if c.get("joke_material"):
            joke_ids.append(m["id"])
    if joke_ids:
        api.apply_label(account, joke_ids, "Joke Material")
        by_label["Joke Material"] = by_label.get("Joke Material", 0) + len(joke_ids)

    important = [
        {"id": m["id"], "from": m.get("from", ""), "subject": m.get("subject", ""),
         "reason": best.get(m["id"], {}).get("reason", "")}
        for m in messages if best.get(m["id"], {}).get("important")
    ]

    return {
        "ok": True,
        "scanned": len(messages),
        "applied": applied,
        "by_label": by_label,
        "important": important,
        "joke_count": len(joke_ids),
        "iterations": i + 1,
        "final_score": final_score,
        "verdict": verdict,
    }


# ---------------------------------------------------------------------------
# AI unsubscribe (free-text criteria) via Critic+Judge
# ---------------------------------------------------------------------------

# The AI decides, per message, whether to unsubscribe based on user criteria.
UNSUBSCRIBE_SCHEMA = {
    "type": "object",
    "properties": {
        "decisions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "unsubscribe": {"type": "boolean",
                                    "description": "True to unsubscribe from this sender."},
                    "reason": {"type": "string",
                               "description": "One concise sentence tying the decision to the user's criteria."},
                },
                "required": ["id", "unsubscribe", "reason"],
            },
        },
    },
    "required": ["decisions"],
}

UNSUB_CRITIC_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "feedback": {"type": "string"},
    },
    "required": ["score", "feedback"],
}

UNSUB_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["accept", "revise"]},
        "reason": {"type": "string"},
    },
    "required": ["verdict"],
}


def _unsub_prompt(messages, criteria, feedback=""):
    p = (
        "You are deciding whether to unsubscribe the user from email senders, "
        "based on the user's stated criteria. For each message, decide "
        "unsubscribe=true only if it clearly matches the user's criteria AND the "
        "message has a usable unsubscribe method (method is 'oneclick' or 'mailto').\n\n"
        f"USER CRITERIA: {criteria}\n\n"
        "Messages (id | from | subject | unsub_method | snippet):\n"
    )
    for m in messages:
        u = m.get("unsub", {})
        p += (
            f"- {m['id']} | {m.get('from','')} | {m.get('subject','')} "
            f"| method={u.get('method','none')} | {m.get('snippet','')[:100]}\n"
        )
    p += (
        "\nRules:\n"
        "- unsubscribe=true ONLY when criteria match AND method != 'none'.\n"
        "- If a message matches criteria but has no usable method, still set "
        "unsubscribe=false and note in reason that it needs manual action.\n"
        "- Be conservative: when unsure, unsubscribe=false.\n"
    )
    if feedback:
        p += f"\nA reviewer gave this feedback on your previous pass. Fix these issues:\n{feedback}\n"
    return p


def _unsub_decide_once(ctx, messages, criteria, feedback=""):
    try:
        result = ctx.llm.complete_structured(
            instructions=_unsub_prompt(messages, criteria, feedback),
            input=[{"type": "text", "text": _unsub_prompt(messages, criteria, feedback)}],
            json_schema=UNSUBSCRIBE_SCHEMA,
            schema_name="gmail_unsub_decision",
            purpose="gmail_ai_unsubscribe",
        )
    except Exception as exc:
        logger.warning("gmail AI unsubscribe decide failed: %s", exc)
        return {"ok": False, "error": f"AI unsubscribe decision failed: {exc}"}
    parsed = getattr(result, "parsed", None)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "AI did not return structured unsubscribe decisions."}
    by_id = {}
    for d in parsed.get("decisions", []):
        if isinstance(d, dict) and d.get("id"):
            by_id[str(d["id"])] = d
    return {"ok": True, "by_id": by_id}


def _unsub_criticize(ctx, messages, criteria, decisions):
    prompt = (
        "You are a strict unsubscribe-decision critic. Review each proposed "
        "unsubscribe against the user's criteria. Flag: unsubscribing when "
        "criteria don't match, missing senders that should be unsubscribed, or "
        "trying to unsubscribe a message with no usable method. Return a score "
        "(1-10) and specific feedback.\n\n"
        f"USER CRITERIA: {criteria}\n\n"
        "Proposed decisions:\n"
    )
    for m in messages:
        d = decisions.get(m["id"], {})
        u = m.get("unsub", {})
        prompt += (
            f"- {m['id']} | {m.get('from','')} | {m.get('subject','')} "
            f"| method={u.get('method','none')} -> unsubscribe={d.get('unsubscribe',False)}\n"
        )
    try:
        result = ctx.llm.complete_structured(
            instructions=prompt,
            input=[{"type": "text", "text": prompt}],
            json_schema=UNSUB_CRITIC_SCHEMA,
            schema_name="gmail_unsub_critic",
            purpose="gmail_unsubscribe_critique",
        )
    except Exception as exc:
        logger.warning("gmail unsubscribe critic failed: %s", exc)
        return {"ok": False, "error": f"Critic failed: {exc}"}
    parsed = getattr(result, "parsed", None)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "Critic did not return structured feedback."}
    return {"ok": True, "score": int(parsed.get("score", 0) or 0),
            "feedback": str(parsed.get("feedback", "")).strip()}


def _unsub_judge(ctx, critique):
    prompt = (
        "You are the final judge for an unsubscribe-decision pass. Decide "
        "whether the decisions are good enough to act on (accept) or need "
        "another revision (revise). Consider the critic's score and feedback.\n\n"
        f"Critic score: {critique.get('score')}/10\n"
        f"Critic feedback: {critique.get('feedback')}\n"
    )
    try:
        result = ctx.llm.complete_structured(
            instructions=prompt,
            input=[{"type": "text", "text": prompt}],
            json_schema=UNSUB_JUDGE_SCHEMA,
            schema_name="gmail_unsub_judge",
            purpose="gmail_unsubscribe_judge",
        )
    except Exception as exc:
        logger.warning("gmail unsubscribe judge failed: %s", exc)
        return {"ok": False, "error": f"Judge failed: {exc}"}
    parsed = getattr(result, "parsed", None)
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "Judge did not return a verdict."}
    return {"ok": True, "verdict": str(parsed.get("verdict", "revise")).lower(),
            "reason": str(parsed.get("reason", "")).strip()}


def unsubscribe_ai(ctx, criteria: str, query: str = "in:inbox",
                   max_results: int = 50, account: str = "",
                   confirm: bool = False, max_iterations: int = 2) -> Dict[str, Any]:
    """Decide which messages to unsubscribe from based on free-text *criteria*.

    Runs a Critic+Judge loop over messages that carry unsubscribe metadata,
    then either returns a plan (confirm=False) or executes the unsubscribes
    (confirm=True) for the accepted decisions.

    Always respects the plugin's unsubscribe safety: only messages with a
    usable method (oneclick or mailto) are ever acted on.
    """
    messages = api.fetch_messages(account_arg=account, query=query,
                                  max_results=max_results, include_snippet=True,
                                  include_unsub=True)
    # Only messages with a usable unsubscribe method are candidates.
    candidates = [m for m in messages if m.get("unsub", {}).get("method", "none") != "none"]
    if not candidates:
        return {"ok": True, "message": "No messages with a usable unsubscribe method matched.",
                "scanned": len(messages), "candidates": 0, "to_unsubscribe": [], "applied": 0}

    feedback = ""
    best = None
    best_score = -1
    final_score = 0
    verdict = "revise"

    for i in range(max_iterations):
        result = _unsub_decide_once(ctx, candidates, criteria, feedback)
        if not result.get("ok"):
            return result
        by_id = result["by_id"]

        critique = _unsub_criticize(ctx, candidates, criteria, by_id)
        if not critique.get("ok"):
            best = by_id
            break
        score = critique.get("score", 0)
        final_score = score
        if score > best_score:
            best_score = score
            best = by_id

        judge = _unsub_judge(ctx, critique)
        if not judge.get("ok"):
            best = by_id
            break
        verdict = judge.get("verdict", "revise")
        if verdict == "accept" or score >= 8:
            best = by_id
            break
        feedback = critique.get("feedback", "")

    if best is None:
        return {"ok": False, "error": "No unsubscribe decisions produced."}

    # Build the plan: decisions where unsubscribe=true AND method usable
    to_unsub = []
    for m in candidates:
        d = best.get(m["id"], {})
        if d.get("unsubscribe"):
            u = m.get("unsub", {})
            to_unsub.append({
                "id": m["id"],
                "from": m.get("from", ""),
                "subject": m.get("subject", ""),
                "method": u.get("method", "none"),
                "target": u.get("one_click_url") or u.get("mailto", ""),
                "reason": d.get("reason", ""),
            })

    if not confirm:
        return {
            "ok": True,
            "scanned": len(messages),
            "candidates": len(candidates),
            "to_unsubscribe": to_unsub,
            "applied": 0,
            "iterations": i + 1,
            "final_score": final_score,
            "verdict": verdict,
            "confirmed": False,
            "message": f"{len(to_unsub)} sender(s) would be unsubscribed. Re-run with confirm=true to execute.",
        }

    # Execute
    applied = 0
    results = []
    for item in to_unsub:
        try:
            r = api.unsubscribe(account_arg=account, message_id=item["id"],
                                method=item["method"], confirm=True)
            applied += 1 if r.get("success") else 0
            results.append({"id": item["id"], "from": item["from"],
                            "success": r.get("success"), "detail": r.get("detail", "")})
        except api.GmailError as exc:
            results.append({"id": item["id"], "from": item["from"],
                            "success": False, "detail": str(exc)})

    return {
        "ok": True,
        "scanned": len(messages),
        "candidates": len(candidates),
        "to_unsubscribe": to_unsub,
        "applied": applied,
        "results": results,
        "iterations": i + 1,
        "final_score": final_score,
        "verdict": verdict,
        "confirmed": True,
    }
