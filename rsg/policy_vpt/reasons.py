"""Reason codes of the learned task skills (``policy.*``, registered beside rsg.motor's)."""

from __future__ import annotations

from rsg.core.outcome import register_reason_codes

LEARNED_POLICY_REASONS: dict[str, str] = {
    "settings_mismatch": "the client settings differ from what the learned policy was trained with (FOV)",
    "missing_tool": "the task needs a tool the hotbar does not show",
    "goal_unreadable": "the channel the goal check reads (HUD or F3) is unreadable",
    "aborted_damage": "the player took damage or fell low while the learned policy ran",
    "aborted_hazard": "fire, lava or a fall appeared while the learned policy ran",
    "aborted_hostile": "a hostile mob came near while the learned policy ran",
    "aborted_screen": "a screen opened (or the player died) while the learned policy ran",
    "wrong_dimension": "the learned task skills run only in the Overworld",
    "budget_exhausted": "the tick budget ran out before the goal check found evidence",
}

register_reason_codes("policy", LEARNED_POLICY_REASONS)


def reason(name: str) -> str:
    if name not in LEARNED_POLICY_REASONS:
        raise KeyError(f"unknown learned-policy reason {name!r}")
    return f"policy.{name}"
