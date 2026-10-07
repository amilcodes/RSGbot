"""Danger-sentinel tunables (engineering knobs: debounce, hysteresis, cool-downs, budgets).

Game numbers (the lava margin, the retreat health) come from the risk policy in force; the
numbers here only decide *how often* the sentinel may act on them. The flag is OFF by
default (docs/DECISIONS.md, "Danger sentinel"). It is switched on for a new process by
``RSG_SENTINEL=1``; ``RSG_SENTINEL_JSON='{...}'`` overrides any other field. (Single underscore
on purpose: ``Settings.load`` takes every ``RSG__*`` variable as a core settings key and
refuses unknown ones.)
"""

from __future__ import annotations

import json
import os
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

__all__ = ["ENV_ENABLED", "ENV_JSON", "SentinelConfig"]

ENV_ENABLED = "RSG_SENTINEL"
ENV_JSON = "RSG_SENTINEL_JSON"
_TRUE = frozenset({"1", "true", "yes", "on"})


class SentinelConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = False

    # -- budget ---------------------------------------------------------------------------------------------------
    budget_ms: float = Field(5.0, gt=0.0)  # target cost of one update(); over-budget updates are counted, never skipped

    # -- confirmation (consecutive views with the signal before a first fire) ------------------------------------------
    confirm: dict[str, int] = Field(
        default_factory=lambda: {
            "fall": 1,
            "lava_in": 1,
            "lava_below": 2,
            "lava_ahead": 2,
            "fire": 2,
            "fireball": 1,
            "aggro": 1,
            "low_health": 2,
            "unknown_screen": 2,
            "structure": 2,
            "inventory_change": 3,
        }
    )
    # -- clearing: IGT seconds without the signal that end an episode (a signal in the hysteresis band keeps it open) --
    clear_s: dict[str, float] = Field(
        default_factory=lambda: {
            "fall": 0.5,
            "lava_in": 2.0,
            "lava_below": 3.0,
            "lava_ahead": 3.0,
            "fire": 2.0,
            "fireball": 5.0,
            "aggro": 8.0,
            "low_health": 3.0,
            "unknown_screen": 1.0,
            "structure": 60.0,
            "inventory_change": 0.0,
        }
    )
    cooldown_s: float = Field(8.0, ge=0.0)  # IGT after an episode ends before the same threat may fire again
    false_alarm_cooldown_s: float = Field(30.0, ge=0.0)  # ... after a first aid reported "no threat" (perception disagreed)
    refire_after_s: float = Field(10.0, ge=0.0)  # a failed first aid may fire once more if the signal is still present this long after
    max_refires: int = Field(1, ge=0, le=3)
    same_spot_radius_blocks: float = Field(6.0, ge=0.0)  # lava: a new episode this close to an earlier one ...
    same_spot_cooldown_s: float = Field(60.0, ge=0.0)  # ... this soon after it is already known to the planner: no fire

    # -- freeze / note rate limit (the expensive part is the planner call the note causes) ----------------------------
    max_freezes: int = Field(3, ge=1)
    freeze_window_s: float = Field(30.0, gt=0.0)  # IGT
    max_chain: int = Field(3, ge=1, le=5)  # first aids run back to back (lava -> fire) before one freeze and one note

    # -- falls (F3 Y motion) -------------------------------------------------------------------------------------------
    fall_onset_blocks: float = Field(3.5, gt=0.0)  # drop since the last non-descending sample (a 2-block ledge jump drops 3.25)
    fall_min_speed_bpt: float = Field(0.45, gt=0.0)  # blocks/tick; free fall passes 0.45 after ~6 ticks, stairs never do
    fall_fast_speed_bpt: float = Field(0.7, gt=0.0)  # this fast alone is a fall (~4 blocks of free fall; a 2-block hop lands at ~0.65)
    teleport_blocks: float = Field(24.0, gt=0.0)  # a jump in Y larger than this between samples resets the tracker
    # physics check (review 2026-10-07): a drop larger than slack_factor x (vanilla free fall from the known speed over
    # dt + slack_ticks ticks) + slack_blocks is an F3 misread or a teleport, never a fall (signals.FallTracker)
    fall_plausible_slack_ticks: int = Field(2, ge=0, le=20)
    fall_plausible_slack_factor: float = Field(1.25, ge=1.0)
    fall_plausible_slack_blocks: float = Field(0.5, ge=0.0)
    # harmless falls (live S1 2026-10-07): a fall costing at most this much (1.16: ceil(distance - 3) HP) and leaving at
    # least fall_keep_hp is watched, never a freeze or an escalation; deeper falls and low health stay DANGER
    fall_harmless_hp: float = Field(2.0, ge=0.0, le=4.0)
    fall_keep_hp: float = Field(10.0, ge=2.0, le=20.0)

    # -- lava ------------------------------------------------------------------------------------------------------------
    lava_enter_blocks: float | None = None  # None: the risk policy's lava_avoid_margin_blocks
    lava_exit_extra_blocks: float = Field(1.5, ge=0.0)  # hysteresis band above the enter distance
    lava_below_half_width_blocks: float = Field(0.5, ge=0.3)  # a lava cell the hitbox column (0.3 + margin) overlaps is under the feet
    lava_below_depth_blocks: float = Field(3.0, ge=0.0)  # ... and at most this far below the feet
    # lava ahead is expected here; "direct.*": the per-step policy's moves have their own corridor lava gate
    # (direct_skill) and it approaches lava on purpose (buckets); lava below / in lava still fire for it
    lava_work_skill_globs: tuple[str, ...] = ("portal.*", "*lava*", "*obsidian*", "*bucket*", "direct.*")

    # -- other dangers -----------------------------------------------------------------------------------------------
    fireball_blocks: float = Field(16.0, gt=0.0)
    fireball_classes: tuple[str, ...] = ("entity.minecraft.fireball", "entity.minecraft.small_fireball")
    low_health_hp: float | None = None  # None: the risk policy's retreat_health_hp
    low_health_exit_margin_hp: float = Field(4.0, ge=0.0)
    lava_safe_blocks: float = Field(4.0, ge=0.0)  # a retreat-based first aid is skipped while lava is this close

    # -- need for thought -------------------------------------------------------------------------------------------
    thought_triggers: bool = True
    structure_cooldown_s: float = Field(180.0, ge=0.0)
    structure_new_site_blocks: float = Field(96.0, ge=0.0)  # a structure of the same kind this far away is a new one
    # planner-chosen item use is not news: "direct.*" (the per-step policy: use / drop / craft / click_slot
    # and it re-reads the hotbar every step) and the Commander's own use / place ops
    inventory_exempt_globs: tuple[str, ...] = (
        "*craft*", "*kit*", "*chest*", "*bank*", "*barter*", "*smelt*", "*furnace*", "*trade*", "*sort*", "*inventory*",
        "*death_recovery*", "*respawn*", "*restock*", "direct.*", "commander.use", "commander.place",
    )
    inventory_family_exempt_globs: dict[str, tuple[str, ...]] = Field(
        default_factory=lambda: {
            "bucket": ("portal.*", "reflex.*", "survival.*", "*bucket*", "*water*", "*lava*", "*clutch*", "*mlg*"),
            "flint_and_steel": ("portal.*", "*light*", "*ignite*"),
            "ender_pearl": ("*pearl*", "*throw*", "endgame.*", "nether.*"),
            "ender_eye": ("endgame.*", "*eye*", "*stronghold*", "*portal_room*"),
            "blaze_rod": ("endgame.*", "*eye*"),
            "bed": ("*bed*", "survival.*", "endgame.*", "*dragon*", "*respawn*"),
            "pickaxe": (),
            "axe": (),
            "shield": (),
        }
    )

    # -- already handled -------------------------------------------------------------------------------------------------
    # a danger never fires while the running call is its own first aid (the reflex-table row) or one of these: the
    # call in charge would be cancelled only to be run again, plus a freeze and a planner call (review 2026-10-07)
    handling_skill_globs: dict[str, tuple[str, ...]] = Field(
        default_factory=lambda: {
            "low_health": ("survival.eat", "survival.seal_in", "survival.sleep_or_seal_in", "*_and_eat"),
            "aggro": ("survival.evade_threat", "survival.seal_in", "survival.break_line_of_sight"),
            "fireball": ("survival.break_line_of_sight",),
            "fire": (),
        }
    )

    # -- responding -----------------------------------------------------------------------------------------------------
    # a chain whose every first aid answered "no threat" (perception disagreed with the trigger) posts its note to
    # context_extras only: no freeze, no ReplanForced (a planner call that would learn nothing; review 2026-10-07)
    quiet_false_alarms: bool = True
    fresh_view_timeout_s: float = Field(1.0, gt=0.0)  # wall: wait for a post-first-aid capture (live: 185 ms, 300-900 under load)
    release_timeout_s: float = Field(0.5, gt=0.0)  # wall: waiting for the body when another REFLEX lease holds it
    unwind_timeout_s: float = Field(0.25, ge=0.0)  # wall: wait for the interrupted call to unwind before the first aid
    settle_timeout_s: float = Field(60.0, gt=0.0)  # wall: the decision loop waits at most this long for a response
    note_max_chars: int = Field(118, ge=40)  # the Commander keeps 120 chars of a ReplanForced reason
    note_history: int = Field(20, ge=1)

    def confirm_for(self, threat: str) -> int:
        return max(1, int(self.confirm.get(threat, 1)))

    def clear_for(self, threat: str) -> float:
        return float(self.clear_s.get(threat, 3.0))

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "SentinelConfig":
        """The process's sentinel config: OFF unless ``RSG_SENTINEL`` is truthy."""
        e = os.environ if env is None else env
        data: dict[str, Any] = {}
        raw = e.get(ENV_JSON)
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{ENV_JSON} is not JSON: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError(f"{ENV_JSON} must be a JSON object")
            data.update(parsed)
        flag = e.get(ENV_ENABLED)
        if flag is not None:
            data["enabled"] = flag.strip().lower() in _TRUE
        return cls(**data)
