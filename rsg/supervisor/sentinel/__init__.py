"""rsg.supervisor.sentinel: the tick-rate danger sentinel (flag OFF by default).

    SentinelConfig      knobs; ``SupervisorConfig.sentinel`` (env: RSG_SENTINEL=1)
    DangerSentinel      pure per-frame core: signals -> episodes (debounce, hysteresis,
                        cool-downs, freeze rate limit) -> at most one Decision
    SentinelHook        inside the Executive: release movement, first aid, freeze, note
    FIRST_AID           the reflex table (threat -> existing reflex / survival skills)

Why it exists, what it replaces and how it is judged: docs/DECISIONS.md ("Danger sentinel").
This package imports only its own config eagerly, so ``rsg.supervisor.config`` can import
:class:`SentinelConfig` without a cycle; everything else loads on first use.
"""

from __future__ import annotations

from typing import Any

from .config import ENV_ENABLED, ENV_JSON, SentinelConfig

__all__ = [
    "ENV_ENABLED",
    "ENV_JSON",
    "FIRST_AID",
    "DangerSentinel",
    "Decision",
    "SentinelConfig",
    "SentinelFired",
    "SentinelHook",
    "SentinelResponded",
    "Threat",
]

_LAZY = {
    "DangerSentinel": ".sentinel",
    "Decision": ".sentinel",
    "SentinelHook": ".hook",
    "SentinelFired": ".events",
    "SentinelResponded": ".events",
    "FIRST_AID": ".table",
    "Threat": ".signals",
}


def __getattr__(name: str) -> Any:
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(name)
    import importlib

    return getattr(importlib.import_module(mod, __name__), name)
