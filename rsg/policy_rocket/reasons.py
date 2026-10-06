"""Reason codes of the pointing-instructed skill (``policy_rocket.*``).

The generic learned-skill reasons (``policy.settings_mismatch``, ``policy.aborted_*``,
``policy.budget_exhausted`` ...) come from :mod:`rsg.policy_vpt.reasons` and are reused as they
are; only what is specific to pointing at a target lives here.
"""

from __future__ import annotations

from rsg.core.outcome import register_reason_codes

ROCKET_REASONS: dict[str, str] = {
    "target_stale": "the frame the target pixel was picked on is no longer available (re-spot the target)",
    "target_outside_frame": "the target pixel or box lies outside the frame or on the HUD",
    "mask_rejected": "SAM 2 gave no usable mask for the target (low score, empty or too large)",
    "target_lost": "ROCKET-3 lost sight of the target and re-pointing failed or ran out",
    "protected_target": "the target is a protected entity; only policy_rocket.interact_protected may target it",
    "refused_target": "the target can never be interacted with by the learned controller (enderman, end crystal)",
    "detections_unavailable": "the interaction needs the entity detector (DETECTIONS channel) and it is unknown",
}

register_reason_codes("policy_rocket", ROCKET_REASONS)


def reason(name: str) -> str:
    if name not in ROCKET_REASONS:
        raise KeyError(f"unknown policy_rocket reason {name!r}")
    return f"policy_rocket.{name}"
