"""The feature flags an attempt ran with, for its results row and the scoreboard (docs/LIVE_RULES.md:
"record mode, input path, capture path and the feature flags in every result row").

Only flags that are OFF by default and awaiting an A/B are listed; ``on`` lists the ones that were on.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

STUDY_FLAGS: tuple[str, ...] = (
    "coded_results",
    "resumable_skills",
    "progress_stop",
    "collect_loop",
    "pending_drops",
    "layered_stuck",
    "incident_capture",
)
"""The early-game study flags (docs/STUDY_EARLY_GAME.md; all OFF by default). ``getattr(cfg, k, False)`` below keeps
the row valid on a config that does not define them yet."""

COMMANDER_FLAGS: tuple[str, ...] = ("progression_context", "objective_tree", "spatial_memory", "search_policy", *STUDY_FLAGS)


def feature_flags(commander_overrides: Mapping[str, Any] | None = None, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``{"on": [...], "commander": {...}, "sentinel": bool}`` (best effort, never raises)."""
    env = os.environ if env is None else env
    out: dict[str, Any] = {"commander": {}, "sentinel": env.get("RSG_SENTINEL", "").strip().lower() in ("1", "true", "yes", "on")}
    try:
        from rsg.commander.config import load_config

        cfg = load_config(env=env, overrides=commander_overrides or None)
        out["commander"] = {k: bool(getattr(cfg, k, False)) for k in COMMANDER_FLAGS}
    except Exception as exc:  # noqa: BLE001 - the row is written whatever the config does
        out["commander_error"] = f"{type(exc).__name__}: {exc}"[:200]
    on = [f"commander.{k}" for k, v in out["commander"].items() if v]
    if out["sentinel"]:
        on.append("sentinel")
    out["on"] = on
    return out


def flags_cell(row: Mapping[str, Any]) -> str:
    """The scoreboard's flags cell: the flags that were on, ``defaults`` when none, ``?`` when unrecorded."""
    f = row.get("flags")
    if not isinstance(f, Mapping):
        return "?"
    on = list(f.get("on") or [])
    return ", ".join(on) if on else "defaults"


__all__ = ["COMMANDER_FLAGS", "STUDY_FLAGS", "feature_flags", "flags_cell"]
