"""Player physics and the hazard-refutation rules the motor, the gates, the alarms and the sentinel share.

One home for the vanilla fall model (gravity, drag, fall damage, "harmless" falls) and for the
F3-block-light rule that refutes a pixel-only lava sighting, so every layer that judges a fall
or a lava sighting reads the same numbers: the motor's walker and block primitives, the gate
predicates, the alarm watchdog (``alarm.falling``, ``alarm.lava``) and the danger sentinel.
Moved here from ``rsg.supervisor.sentinel.signals`` and ``rsg.gates.policy`` (cleanup A1-5,
2026-10-07): the motor is the lowest of the four consumers, so the others import downward and
nothing in ``rsg.motor`` reaches into the supervisor or the gates for a formula. Depends on
``rsg.core`` only.
"""

from __future__ import annotations

import math
from typing import Any

from rsg.core.provenance import Provenance
from rsg.core.worldview import WorldView

__all__ = [
    "DRAG",
    "FALL_FREE_BLOCKS",
    "FALL_KEEP_HP",
    "GRAVITY_BPT2",
    "HARMLESS_FALL_HP",
    "LAVA_LIGHT_REFUTE_MAX",
    "MAX_FALL_SPEED_BPT",
    "fall_damage_hp",
    "fall_distance_at_speed",
    "fall_is_harmless",
    "light_refutes_pixel_lava",
    "max_fall_drop",
    "pixel_lava_refuted",
]


# --- falls --------------------------------------------------------------------------------------------------------


MAX_FALL_SPEED_BPT = 4.0
"""Faster than the player's terminal fall speed (3.92 blocks/tick): not a fall but a teleport."""

GRAVITY_BPT2 = 0.08
DRAG = 0.98
"""Vanilla player vertical motion per tick while falling: ``v = (v + 0.08) * 0.98`` (downward positive)."""


def max_fall_drop(v0_bpt: float, ticks: int) -> float:
    """Blocks a free fall starting at downward speed ``v0_bpt`` covers in ``ticks`` ticks (vanilla
    gravity and drag, capped at terminal speed): the most a real fall can descend between samples."""
    v, d = max(0.0, v0_bpt), 0.0
    for _ in range(max(0, ticks)):
        v = min((v + GRAVITY_BPT2) * DRAG, 3.92)
        d += v
    return d


FALL_FREE_BLOCKS = 3.0
"""1.16.1 ``LivingEntity#computeFallDamage``: ``ceil(fall_distance - 3)`` HP (no jump boost, no
feather falling, no water / hay / slime landing)."""
HARMLESS_FALL_HP = 2.0
FALL_KEEP_HP = 10.0  # a fall that would leave less health than this is never harmless (the retreat threshold)


def fall_damage_hp(drop_blocks: float) -> int:
    """Fall damage (HP) of a fall of ``drop_blocks``."""
    return max(0, math.ceil(drop_blocks - FALL_FREE_BLOCKS - 1e-6))


def fall_distance_at_speed(v_bpt: float) -> float:
    """Blocks a free fall from rest has covered before its downward speed exceeds ``v_bpt`` (a lower
    bound of the fall so far when ``v_bpt`` is a sample's mean descent speed)."""
    v = d = 0.0
    for _ in range(400):
        nv = min((v + GRAVITY_BPT2) * DRAG, 3.92)
        if nv > v_bpt or nv <= v:
            break
        v = nv
        d += v
    return d


def fall_is_harmless(drop_blocks: float, health: float | None, *, max_hp: float = HARMLESS_FALL_HP, keep_hp: float = FALL_KEEP_HP) -> bool:
    """A fall of ``drop_blocks`` costs at most ``max_hp`` and leaves at least ``keep_hp`` (health
    unknown: only a damage-free fall is harmless). Live S1 2026-10-07 (attempt 162022): 3.3- and
    4.0-block drops down a mountain (0.5-1 heart at full health) froze the game and escalated to the
    top-level model as DANGER falls."""
    dmg = fall_damage_hp(drop_blocks)
    if dmg <= 0:
        return True
    if health is None:
        return False
    return dmg <= max_hp and health - dmg >= keep_hp


# --- pixel lava versus the F3 block light -------------------------------------------------------------------------


LAVA_LIGHT_REFUTE_MAX = 4
LAVA_LIGHT_REFUTE_RANGE = 2.5  # blocks: the lava margin the light rule speaks for (no refutation for a wider margin)
"""F3 block light at the player's cell at or below this refutes a PIXEL lava sighting within the lava
margin. Lava emits light 15, one level less per block of air path; lava the camera can see within the
margin (a horizontal gap of 2, up to 4 below or 3 above) is at most ~9 blocks of air path from the
player's cell, so the block light there is at least 6. Live S1 2026-10-07 (attempt 162022): "lava 0.6
blocks away" on a mountain slope with F3 "Client Light: 15 (15 sky, 0 block)": a rose bush (fixed in
the detector); the alarm, the ledge-guard reflex and the walker all stopped on it."""


def light_refutes_pixel_lava(f3: Any) -> bool:
    """The F3 reading's block light (``light_block``) says no lava is within the lava margin, so a
    pixel-only lava sighting there is a false positive. Unknown light refutes nothing; the F3
    targeted-fluid line (the crosshair on lava) is never refuted by it."""
    b = getattr(f3, "light_block", None) if f3 is not None else None
    return isinstance(b, int) and not isinstance(b, bool) and 0 <= b <= LAVA_LIGHT_REFUTE_MAX


def pixel_lava_refuted(view: WorldView, f3: Any, margin: float) -> bool:
    """The hazard reading is the pixel detector's and the F3 block light rules out lava within the
    lava margin (:func:`light_refutes_pixel_lava`): its lava sightings there are false positives.
    Live S1 2026-10-07 (attempt 162022): DANGER lava_ahead "lava 0.6 blocks away" froze the game
    and escalated with F3 block light 0 (a rose bush); the reflex then failed and blocked the only
    slope down the mountain."""
    r = view.hazards
    return margin <= LAVA_LIGHT_REFUTE_RANGE and r is not None and getattr(r, "provenance", None) is Provenance.PIXEL_DETECTOR and light_refutes_pixel_lava(f3)
