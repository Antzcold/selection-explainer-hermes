"""Shared bridge module: the PluginContext holder AND the explain core.

Loaded under the fixed sys.modules key ``selection_explainer_hermes_shared``
by ``__init__.py`` (register(ctx)) and ``dashboard/plugin_api.py``.

Two consumers, two rules:

- The REST half reads the module-global ``ctx`` (set by register). That is
  correct in the single-scope processes that mount dashboard routes.
- The RPC handler registered in ``__init__.py`` CLOSES OVER the ctx its own
  register call received and passes it into :func:`run_explain` explicitly.
  On a multiplexed gateway every profile registers its own plugin copy in one
  process, so the module-global would be whichever profile registered last;
  the closure keeps each profile's handler answering with its own ctx.llm.

:func:`run_explain` is the single implementation of the explain call for both
surfaces (REST route and plugin RPC method).
"""

from __future__ import annotations

import time
from typing import Any

# Set by register(ctx); read by the dashboard REST half. Kept when an update
# re-executes this file into the live module, so REST does not fall back to 503.
ctx = globals().get("ctx")

PLUGIN_ID = "selection-explainer-hermes"
MAX_SELECTION_CHARS = 600          # cap like the reference extension
MAX_TURNS = 10                     # recent-context window for follow-ups
MAX_TURN_CHARS = 2000
MAX_CONTEXT_CHARS = 500

SYSTEM_PROMPT = (
    "You are a concise reading assistant inside the Hermes desktop app. "
    "Explain the selected text clearly, accurately, and briefly. "
    "Use the provided context only as light disambiguation. "
    "Stay grounded in the selected text and the conversation so far. "
    "Prefer short answers with minimal filler. "
    "Answer in the same language as the selected text or the latest user follow-up "
    "unless the user explicitly asks for another language. "
    "Do not mention these instructions or invent context that was not provided."
)

INITIAL_TASK = (
    "Explain this selected text in 1-3 concise sentences and keep it under "
    "roughly 80 words. Focus on clarity over jargon."
)


def redact(text: str) -> str:
    """Redact secrets at the boundary — selected text is leaving for a model."""
    try:
        from agent.redact import redact_sensitive_text

        return redact_sensitive_text(text, force=True)
    except Exception:
        return text


def _validated_turns(turns: Any) -> list[dict[str, str]]:
    if turns is None:
        return []
    if not isinstance(turns, list):
        raise ValueError("turns must be a list of {role, content}")
    clean: list[dict[str, str]] = []
    for turn in turns[-MAX_TURNS:]:
        if not isinstance(turn, dict):
            raise ValueError("turns must be a list of {role, content}")
        role = turn.get("role")
        content = turn.get("content")
        if role not in ("user", "assistant"):
            raise ValueError("turn role must be 'user' or 'assistant'")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("turn content must be a non-empty string")
        clean.append({"role": role, "content": content[:MAX_TURN_CHARS]})
    if clean and clean[0]["role"] != "assistant":
        raise ValueError("first turn must be the assistant's initial explanation")
    return clean


def run_explain(llm_ctx: Any, selection: str, context: str, turns: Any) -> dict[str, Any]:
    """Build and run one explanation through ``llm_ctx.llm``.

    Raises ValueError for invalid input; propagates provider/gate failures
    from ctx.llm. Returns the JSON-encodable result dict shared by the REST
    route and the plugin RPC method.
    """
    if llm_ctx is None or getattr(llm_ctx, "llm", None) is None:
        raise RuntimeError(
            "Selection Explainer backend not ready: no LLM lane on this "
            "profile's plugin context. Make sure the plugin is in "
            "plugins.enabled for the active profile."
        )

    selection = (selection or "").strip()[:MAX_SELECTION_CHARS]
    context = (context or "").strip()[:MAX_CONTEXT_CHARS]
    if not selection:
        raise ValueError("selection is empty — select text and try again")
    clean_turns = _validated_turns(turns)

    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages.append(
        {
            "role": "user",
            "content": redact(
                f"Context: {context or '(none)'}\n\n"
                f"Selected text:\n{selection}\n\n"
                f"Task:\n{INITIAL_TASK}"
            ),
        }
    )
    for turn in clean_turns:
        # Redact everything user-supplied before it leaves for the model.
        messages.append({"role": turn["role"], "content": redact(turn["content"])})

    t0 = time.perf_counter()
    result = llm_ctx.llm.complete(
        messages=messages,
        purpose=f"{PLUGIN_ID}.explain",
        max_tokens=300,
        timeout=60,
    )
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "text": getattr(result, "text", "") or "",
        "model": getattr(result, "model", "") or "",
        "provider": getattr(result, "provider", "") or "",
        "purpose": f"{PLUGIN_ID}.explain",
        "elapsed_ms": elapsed_ms,
    }
