"""Selection Explainer — backend API routes.

Mounted by the Hermes web server at ``/api/plugins/selection-explainer-hermes/``
once the plugin is in ``plugins.enabled``. The single ``POST /explain`` route
builds a chat completion through ``ctx.llm.complete()`` — host-owned
credentials, the user's active provider/model, audited via ``purpose``.

The explain core (prompts, caps, redaction, the ctx.llm call) lives in
``../_shared.py`` so the plugin RPC method registered in ``../__init__.py``
serves the exact same behavior. This file adds only the HTTP surface: pydantic
validation, and the 503/502/400 error mapping.

Routes:
    POST /explain    body: {selection, context?, turns?} → {text, model, provider, elapsed_ms}
                     turns: the card's mini-chat after the initial answer —
                     [{role: 'assistant'|'user', content}] in order; an empty
                     list asks for the initial explanation.
    GET  /health     → {ok, backend, plugin}
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import sys
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

_log = logging.getLogger(__name__)
router = APIRouter()

PLUGIN_ID = "selection-explainer-hermes"
_SHARED_KEY_BASE = "selection_explainer_hermes_shared"


def _shared_path() -> Path:
    return Path(__file__).resolve().parent.parent / "_shared.py"


def _shared() -> Any:
    """The bridge module for THIS package copy, refreshed when its file changes.

    Per-dir sys.modules key (every profile's copy on a multiplexed gateway is
    its own module) plus an (mtime, size) stamp so a plugin update re-executes
    the bridge into the SAME module object — see ``../__init__.py``.
    """
    path = _shared_path()
    try:
        stamp = (path.stat().st_mtime_ns, path.stat().st_size)
    except OSError:
        stamp = None
    key = f"{_SHARED_KEY_BASE}_{hashlib.sha256(str(path.parent).encode()).hexdigest()[:12]}"
    mod = sys.modules.get(key)
    if mod is None:
        spec = importlib.util.spec_from_file_location(key, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[key] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(key, None)
            raise
        mod.__dict__["_shared_stamp"] = stamp
        return mod
    if stamp is not None and getattr(mod, "_shared_stamp", None) != stamp:
        # The package updated on disk: re-execute into the same module object
        # (register(ctx) re-fills ctx on the registration that follows).
        spec = importlib.util.spec_from_file_location(key, path)
        spec.loader.exec_module(mod)
        mod.__dict__["_shared_stamp"] = stamp
    return mod


def _llm_context() -> Optional[Any]:
    ctx = getattr(_shared(), "ctx", None)
    if ctx is not None and getattr(ctx, "llm", None) is not None:
        return ctx
    return None


class Turn(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    content: str = Field(..., min_length=1)


class ExplainBody(BaseModel):
    selection: str = Field(..., max_length=10_000)  # emptiness gets a clear 400 in the handler
    context: str = Field(default="", max_length=500)  # mirrors _shared.MAX_CONTEXT_CHARS
    turns: list[Turn] = Field(default_factory=list)


@router.post("/explain")
def explain(body: ExplainBody) -> dict[str, Any]:
    ctx = _llm_context()
    if ctx is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Selection Explainer backend not ready: register(ctx) has not run in "
                "this process. Make sure the plugin is in plugins.enabled and the "
                "backend (hermes serve / gateway) was restarted after enabling."
            ),
        )

    shared = _shared()
    _log.info(
        "explain call: selection=%d chars, context=%d chars, turns=%d",
        len(body.selection), len(body.context or ""), len(body.turns),
    )

    try:
        return shared.run_explain(
            ctx,
            body.selection,
            body.context or "",
            [{"role": t.role, "content": t.content} for t in body.turns],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — surface any provider/gate failure as 502
        _log.exception("selection-explainer: ctx.llm.complete failed")
        raise HTTPException(status_code=502, detail=f"LLM call failed: {exc}") from exc


@router.get("/health")
def health() -> dict[str, Any]:
    shared = _shared()
    ready = _llm_context() is not None
    return {
        "ok": True,
        "backend": "ctx-llm" if ready else "missing-context",
        "plugin": PLUGIN_ID,
        "rpc": "plugin.selection-explainer-hermes.explain",
        "max_selection_chars": shared.MAX_SELECTION_CHARS,
    }
