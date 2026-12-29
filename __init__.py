"""Selection Explainer — Hermes Agent plugin (Python half).

``register(ctx)`` does two things:

1. Stores the host PluginContext in the shared bridge module (``_shared.py``)
   so the dashboard REST half (``dashboard/plugin_api.py``) can reach
   ``ctx.llm`` in the single-scope processes that mount dashboard routes.
2. Registers the plugin RPC method ``plugin.selection-explainer-hermes.explain``
   — the profile-correct surface the desktop half calls since Hermes 1.1.x:
   the gateway serves it from the CALLING profile's own plugin registry, and
   the handler closes over THIS registration's ctx, so on a multiplexed
   gateway each profile's window explains with that profile's active model.

``_shared.py`` is loaded by path (spec_from_file_location) from both this file
and ``plugin_api.py`` under one deterministic ``sys.modules`` key, so both
sides see the same module object even though the host imports each file
standalone, without a package.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_SHARED_KEY = "selection_explainer_hermes_shared"


def _shared() -> Any:
    mod = sys.modules.get(_SHARED_KEY)
    if mod is not None:
        return mod
    path = Path(__file__).resolve().with_name("_shared.py")
    spec = importlib.util.spec_from_file_location(_SHARED_KEY, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_SHARED_KEY] = mod
    spec.loader.exec_module(mod)
    return mod


def register(ctx) -> None:
    """Bridge the host PluginContext to the REST half; serve the RPC method.

    No tools, no hooks: the plugin's surfaces are the desktop half's chip/card
    (app-global JS), this RPC method (per profile) and the REST routes
    (dashboard/serve scope).
    """
    shared = _shared()
    shared.ctx = ctx  # REST half: read by dashboard/plugin_api.py

    register_rpc = getattr(ctx, "register_rpc", None)
    if callable(register_rpc):
        def explain_rpc(params, *, session_id=None, **kwargs):  # noqa: ANN001, ANN202
            # Closes over THIS registration's ctx: on a multiplexed gateway
            # every profile registers its own copy, and the shared module
            # global would hold whichever profile registered last. Passing the
            # closure ctx into run_explain keeps the answer on the calling
            # profile's active model.
            body = params if isinstance(params, dict) else {}
            return shared.run_explain(
                ctx,
                body.get("selection", ""),
                body.get("context", ""),
                body.get("turns") or [],
            )

        register_rpc("explain", explain_rpc)

    return None
