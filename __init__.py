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

The bridge (``_shared()``) uses a sys.modules key derived from the package
directory and an (mtime, size) stamp on ``_shared.py``:

- Per-dir key: on a multiplexed gateway every profile loads its OWN copy of
  the package in one process; one fixed key would make them overwrite each
  other's ctx and flap the REST half between profiles.
- Stamp refresh: the host re-imports ``__init__.py`` when the file changes on
  disk, but sys.modules keeps the bridge the PREVIOUS version loaded — the
  new code then calls attributes the old module never had (the 0.2.0
  ``AttributeError: ... has no attribute 'run_explain'`` in the gateway). A
  changed stamp re-executes the file into the SAME module object, so every
  holder keeps seeing one module with the new surface.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

_SHARED_KEY_BASE = "selection_explainer_hermes_shared"


def _shared_path() -> Path:
    return Path(__file__).resolve().with_name("_shared.py")


def _shared() -> Any:
    """The bridge module for THIS package copy, refreshed when its file changes."""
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
            # every profile registers its own copy, and a shared module global
            # would be whichever profile registered last. Passing the closure
            # ctx into run_explain keeps the answer on the calling profile's
            # active model.
            body = params if isinstance(params, dict) else {}
            return shared.run_explain(
                ctx,
                body.get("selection", ""),
                body.get("context", ""),
                body.get("turns") or [],
            )

        register_rpc("explain", explain_rpc)

    return None
