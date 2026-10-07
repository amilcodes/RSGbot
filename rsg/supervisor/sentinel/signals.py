"""What the sentinel reads from one WorldView: per-threat signals (present / hold / absent).

Every detector is a few comparisons over readings perception already produced (F3, HUD,
hazards, detections, screen) or over the AlarmWatchdog's hits for the frame (subtitle
matching stays in :mod:`rsg.supervisor.alarms`; the sentinel never re-matches subtitles).
No pixels are touched here: the classical lava / fire pixel tests live in perception
(HAZARDS channel, HUD overlay flags) and arrive as readings. That keeps one update well
inside the 5 ms budget (measured in tests/supervisor/test_sentinel.py).

Readings are taken at *danger* evidence level (``danger_value``: any value, any
confidence), as the alarm watchdog does: a low-confidence lava reading is still lava. An
unknown reading gives no signal (never "absent"), so a frame the pause menu occludes
neither starts nor ends an episode.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Any, Iterable, Mapping

from rsg.core.observation import HazardKind, ScreenType
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import WorldView
from rsg.gates.policy import danger_value, light_refutes_pixel_lava

__all__ = [
    "AGGRO_ALARMS",
    "DANGER",
    "FIREBALL_ALARMS",
    "OWNED_ALARMS",
    "SEVERITY",
    "STRUCTURE_BLOCKS",
    "STRUCTURE_PHASES",
    "THOUGHT",
    "FallTracker",
    "Sig",
    "Signal",
    "Threat",
    "hotbar_families",
    "item_family",
    "fall_damage_hp",
    "fall_distance_at_speed",
    "fall_is_harmless",
    "lava_signals",
    "pixel_lava_refuted",
    "matches_any",
    "structure_kind",
]


class Threat(StrEnum):
    # dangers: release movement, first aid, freeze, DANGER note
    FALL = "fall"
    LAVA_IN = "lava_in"
    LAVA_BELOW = "lava_below"
    LAVA_AHEAD = "lava_ahead"
    FIRE = "fire"
    FIREBALL = "fireball"
    AGGRO = "aggro"
    LOW_HEALTH = "low_health"
    # need for thought: release movement, freeze, THOUGHT note (no first aid)
    UNKNOWN_SCREEN = "unknown_screen"
    STRUCTURE = "structure"
    INVENTORY_CHANGE = "inventory_change"


DANGER: frozenset[Threat] = frozenset({Threat.FALL, Threat.LAVA_IN, Threat.LAVA_BELOW, Threat.LAVA_AHEAD, Threat.FIRE, Threat.FIREBALL, Threat.AGGRO, Threat.LOW_HEALTH})
THOUGHT: frozenset[Threat] = frozenset({Threat.UNKNOWN_SCREEN, Threat.STRUCTURE, Threat.INVENTORY_CHANGE})

SEVERITY: dict[Threat, int] = {
    Threat.FALL: 100,  # a timing window: the clutch is now or never
    Threat.LAVA_IN: 95,
    Threat.LAVA_BELOW: 90,
    Threat.FIRE: 70,
    Threat.FIREBALL: 65,
    Threat.AGGRO: 60,
    Threat.LOW_HEALTH: 50,
    Threat.LAVA_AHEAD: 40,
    Threat.UNKNOWN_SCREEN: 20,
    Threat.STRUCTURE: 10,
    Threat.INVENTORY_CHANGE: 10,
}
"""Higher wins when several threats fire on one frame; a higher one escalates over a running first aid."""

FIREBALL_ALARMS: frozenset[str] = frozenset({"alarm.ghast_shoots", "alarm.blaze_shoots"})
AGGRO_ALARMS: frozenset[str] = frozenset(
    {
        "alarm.hostile.piglin_angry",
        "alarm.hostile.zombified_piglin_angry",
        "alarm.hostile.hoglin_angry",
        "alarm.hostile.hoglin_attacks",
        "alarm.hostile.zoglin_angry",
    }
)
OWNED_ALARMS: dict[str, Threat | None] = {
    "alarm.falling": Threat.FALL,
    "alarm.lava_in_view": None,  # lava is read from the readings (hysteresis); the hit itself is only consumed
    "alarm.on_fire": None,  # fire / lava overlay: read from the HUD
    "alarm.low_health": None,  # read from the HUD with an exit margin
    **{a: Threat.FIREBALL for a in FIREBALL_ALARMS},
    **{a: Threat.AGGRO for a in AGGRO_ALARMS},
}
"""Alarm ids the sentinel answers when it is on. Their hits never reach the executive's own
alarm path (no second pause, no advisory); every other alarm passes through unchanged."""


class Sig(IntEnum):
    ABSENT = 0
    HOLD = 1  # inside the hysteresis band: keeps an open episode open, never starts one
    PRESENT = 2


@dataclass(frozen=True)
class Signal:
    threat: Threat
    sig: Sig
    detail: str = ""
    key: str = ""  # sub-key of the episode (structure kind, item family); "" for one episode per threat
    where: Vec3 | None = None  # for same-spot suppression (lava)
    alarm_id: str | None = None  # the watchdog hit it came from, if any
    hit: Any = None  # that AlarmHit (threat-response cues are built from it)


def matches_any(name: str | None, globs: Iterable[str]) -> bool:
    return name is not None and any(fnmatch.fnmatchcase(name, g) for g in globs)


def _f3(view: WorldView) -> Any:
    return danger_value(view.f3)


def _hud(view: WorldView) -> Any:
    return danger_value(view.hud)


def _fmt(v: Vec3 | None) -> str:
    return "?" if v is None else f"{v.x:.0f},{v.y:.0f},{v.z:.0f}"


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


class FallTracker:
    """Fall onset from F3 Y samples: drop since the last non-descending sample plus the current
    descent speed. A jump's apex, a step down and a staircase never reach both thresholds; a
    free fall passes them a few ticks after leaving the ground. A descent faster than
    ``fast_speed_bpt`` is a fall on its own (sparse captures: the first sample may come mid-fall,
    so the measured drop understates it).

    Physics check (adversarial review, 2026-10-07): when the speed at the previous sample is
    known (it was standing, or the previous interval was a plausible descent), a drop larger than
    a vanilla free fall from that speed could cover in ``dt + slack`` ticks (x ``slack_factor``,
    + ``slack_blocks``) is not a fall: it is an F3 misread (one wrong digit: 64 -> 61) or an
    unseen teleport (a pearl landing lower). Such a sample gives no signal and restarts the
    tracker from it with the speed unknown, so a real fall misjudged this way is still caught on
    the next sample (one capture later). Without this a single misread from standing fired a
    FALL (confirm 1), and the water clutch then poured water at the feet of a standing player.
    ``last_state`` names what the last sample was (the sentinel gates the watchdog's own
    ``alarm.falling`` hit with it)."""

    def __init__(
        self,
        onset_blocks: float,
        min_speed_bpt: float,
        teleport_blocks: float,
        fast_speed_bpt: float = 0.7,
        *,
        slack_ticks: int = 2,
        slack_factor: float = 1.25,
        slack_blocks: float = 0.5,
    ) -> None:
        self.onset = float(onset_blocks)
        self.min_speed = float(min_speed_bpt)
        self.fast = float(fast_speed_bpt)
        self.teleport = float(teleport_blocks)
        self.slack_ticks = int(slack_ticks)
        self.slack_factor = float(slack_factor)
        self.slack_blocks = float(slack_blocks)
        self.top: float | None = None
        self.prev: tuple[int, float] | None = None
        self.v_end: float | None = None  # downward speed at the previous sample (None: unknown)
        self.dim: Any = None
        self.last_state = "none"  # none | reset | teleport | still | descending | implausible | same_instant | unknown
        self.implausible = 0
        self.harmless_hp = HARMLESS_FALL_HP
        self.keep_hp = FALL_KEEP_HP
        self.last_harmless = False  # the descent so far (or the one the last sample measured) costs <= harmless_hp
        self.harmless = 0  # samples past the onset judged harmless (no signal)

    def reset(self) -> None:
        self.top = self.prev = self.v_end = None

    def plausible_drop(self, dt: int) -> float | None:
        """The largest drop a real fall can show over ``dt`` ticks from the last sample (None: speed unknown)."""
        if self.v_end is None:
            return None
        return self.slack_factor * max_fall_drop(self.v_end, dt + self.slack_ticks) + self.slack_blocks

    def update(self, view: WorldView) -> Signal | None:
        f3 = _f3(view)
        hud = _hud(view)
        y = None if f3 is None or f3.xyz is None else float(f3.xyz.y)
        if y is None:
            self.last_state = "unknown"
            return None  # unknown: keep the state, no signal
        death = danger_value(view.death)
        if (death is not None and death.dead) or (hud is not None and (hud.mounted or hud.underwater)):
            self.reset()
            self.last_state = "reset"
            return Signal(Threat.FALL, Sig.ABSENT)
        dim = getattr(f3, "dimension", None)
        if dim is not None and self.dim is not None and dim != self.dim:
            self.reset()
        if dim is not None:
            self.dim = dim
        tick = int(view.clock.igt_ticks)
        prev = self.prev
        if prev is None or self.top is None:
            self.prev, self.top, self.v_end = (tick, y), y, None
            self.last_state = "reset"
            return Signal(Threat.FALL, Sig.ABSENT)
        dt = tick - prev[0]
        if dt < 0 or abs(prev[1] - y) > self.teleport or (dt > 0 and abs(prev[1] - y) / dt > MAX_FALL_SPEED_BPT):
            self.prev, self.top, self.v_end = (tick, y), y, None  # the clock went back, a teleport (pearl, respawn) or a bad read
            self.last_state = "teleport"
            return Signal(Threat.FALL, Sig.ABSENT)
        if dt == 0:
            self.last_state = "same_instant"
            return None  # the same instant (a paused world): no motion information
        dy = prev[1] - y  # positive: descending
        if dy <= 1e-3:
            self.prev, self.top, self.v_end = (tick, y), y, 0.0  # standing or rising: the next descent is measured from here
            self.last_state = "still"
            self.last_harmless = False
            return Signal(Threat.FALL, Sig.ABSENT)
        bound = self.plausible_drop(dt)
        if bound is not None and dy > bound:
            # faster than any fall from the known speed: a misread or a teleport, not a fall
            self.prev, self.top, self.v_end = (tick, y), y, None
            self.implausible += 1
            self.last_state = "implausible"
            return None
        self.prev = (tick, y)
        speed = dy / dt
        self.v_end = speed + GRAVITY_BPT2 * dt / 2.0  # the interval's mean speed is its mid-point speed
        self.last_state = "descending"
        drop = self.top - y
        # the fall so far: the measured drop, or what the speed proves when the first sample came mid-fall
        est = max(drop, fall_distance_at_speed(speed))
        health = getattr(hud, "health", None) if hud is not None else None
        self.last_harmless = fall_is_harmless(est, health, max_hp=self.harmless_hp, keep_hp=self.keep_hp)
        if (drop >= self.onset and speed >= self.min_speed) or speed >= self.fast:  # speed alone: the first sample came mid-fall
            if self.last_harmless:
                # a drop that costs at most a heart at this health (a 4-block ledge on a mountain): watched,
                # never a freeze or an escalation; a deeper fall turns PRESENT on a later sample
                self.harmless += 1
                return Signal(Threat.FALL, Sig.HOLD)
            return Signal(Threat.FALL, Sig.PRESENT, f"falling {drop:.1f} blocks at {speed * 20:.0f} b/s, y {y:.0f}", where=f3.xyz)
        return Signal(Threat.FALL, Sig.HOLD)


# --- lava -----------------------------------------------------------------------------------------------------------


def _cell_under_feet(feet: Vec3, cell: Vec3, half_width: float, depth: float) -> bool:
    """A lava cell the player's hitbox column overlaps (``half_width`` around the feet: 0.3 is the
    hitbox, the rest a margin), from the feet cell itself down to ``depth`` blocks below it."""
    x0, z0 = math.floor(cell.x), math.floor(cell.z)
    hw = half_width
    if not (feet.x + hw > x0 and feet.x - hw < x0 + 1 and feet.z + hw > z0 and feet.z - hw < z0 + 1):
        return False
    dy = math.floor(feet.y) - math.floor(cell.y)
    return 0 <= dy <= depth


def pixel_lava_refuted(view: WorldView, f3: Any, margin: float) -> bool:
    """The hazard reading is the pixel detector's and the F3 block light rules out lava within the
    lava margin (``rsg.gates.policy.light_refutes_pixel_lava``): its lava sightings there are false
    positives. Live S1 2026-10-07 (attempt 162022): DANGER lava_ahead "lava 0.6 blocks away" froze
    the game and escalated with F3 block light 0 (a rose bush); the reflex then failed and blocked
    the only slope down the mountain."""
    from rsg.core.provenance import Provenance

    r = view.hazards
    return margin <= 2.5 and r is not None and getattr(r, "provenance", None) is Provenance.PIXEL_DETECTOR and light_refutes_pixel_lava(f3)


def lava_signals(view: WorldView, *, enter: float, exit_: float, half_width: float, depth: float) -> list[Signal]:
    """LAVA_IN (overlay), LAVA_BELOW (a lava cell in the feet column) and LAVA_AHEAD (lava within
    ``enter`` blocks; HOLD up to ``exit_``). Unknown channels give no signal for that threat."""
    out: list[Signal] = []
    hud = _hud(view)
    if hud is not None and hud.in_lava_overlay is not None:
        out.append(Signal(Threat.LAVA_IN, Sig.PRESENT if hud.in_lava_overlay else Sig.ABSENT, "in lava (HUD overlay)" if hud.in_lava_overlay else ""))
    f3 = _f3(view)
    feet: Vec3 | None = None if f3 is None else f3.xyz
    below: Signal | None = None
    nearest: float | None = None
    near_where: Vec3 | None = None
    known = False
    # F3 targeted fluid: the crosshair is on a lava cell
    if f3 is not None and f3.targeted_fluid_id is not None:
        known = True
        if "lava" in f3.targeted_fluid_id and f3.targeted_fluid is not None and feet is not None:
            b = f3.targeted_fluid
            cell = Vec3(float(b.x), float(b.y), float(b.z))
            if _cell_under_feet(feet, cell, half_width, depth):
                below = Signal(Threat.LAVA_BELOW, Sig.PRESENT, f"lava under the feet at {b.x},{b.y},{b.z} (F3 fluid)", where=cell)
            else:
                d = math.dist((feet.x, feet.y, feet.z), (b.x + 0.5, b.y + 0.5, b.z + 0.5))
                nearest, near_where = d, cell
    hz = danger_value(view.hazards)
    refuted = hz is not None and pixel_lava_refuted(view, f3, enter)
    if hz is not None:
        known = True
        for h in hz:
            if h.kind is not HazardKind.LAVA:
                continue
            if refuted and (h.distance_est is None or h.distance_est <= exit_):
                continue  # a pixel sighting the F3 block light contradicts (no lava within the margin)
            if h.position is not None and feet is not None and below is None and _cell_under_feet(feet, h.position, half_width, depth):
                below = Signal(Threat.LAVA_BELOW, Sig.PRESENT, f"lava under the feet at {_fmt(h.position)} (hazard)", where=h.position)
                continue
            if h.distance_est is not None and (nearest is None or h.distance_est < nearest):
                nearest, near_where = float(h.distance_est), h.position
    dets = danger_value(view.detections)
    if dets is not None:
        known = True
        for d in dets:
            if d.cls == "hazard.lava" and d.distance_est is not None and (nearest is None or d.distance_est < nearest):
                nearest, near_where = float(d.distance_est), None
    if below is not None:
        out.append(below)
    elif known:
        out.append(Signal(Threat.LAVA_BELOW, Sig.ABSENT))
    if nearest is not None and nearest <= enter:
        out.append(Signal(Threat.LAVA_AHEAD, Sig.PRESENT, f"lava {nearest:.1f} blocks away (margin {enter:g})", where=near_where or feet))
    elif nearest is not None and nearest <= exit_:
        out.append(Signal(Threat.LAVA_AHEAD, Sig.HOLD, where=near_where or feet))
    elif known:
        out.append(Signal(Threat.LAVA_AHEAD, Sig.ABSENT))
    return out


def lava_within(view: WorldView, blocks: float) -> bool:
    """Any lava reading (hazard, detection, overlay, F3 fluid) within ``blocks`` (first-aid safety)."""
    hud = _hud(view)
    if hud is not None and hud.in_lava_overlay:
        return True
    for h in danger_value(view.hazards) or ():
        if h.kind is HazardKind.LAVA and (h.distance_est is None or h.distance_est <= blocks):
            return True
    for d in danger_value(view.detections) or ():
        if d.cls == "hazard.lava" and (d.distance_est is None or d.distance_est <= blocks):
            return True
    f3 = _f3(view)
    if f3 is not None and f3.targeted_fluid_id and "lava" in f3.targeted_fluid_id and f3.targeted_fluid is not None and f3.xyz is not None:
        b = f3.targeted_fluid
        if math.dist((f3.xyz.x, f3.xyz.y, f3.xyz.z), (b.x + 0.5, b.y + 0.5, b.z + 0.5)) <= blocks:
            return True
    return False


# --- fire, fireballs, health ---------------------------------------------------------------------------------------


def fire_signal(view: WorldView) -> Signal | None:
    hud = _hud(view)
    if hud is None or hud.on_fire is None:
        return None
    burning = bool(hud.on_fire) and not bool(hud.in_lava_overlay)
    return Signal(Threat.FIRE, Sig.PRESENT if burning else Sig.ABSENT, "on fire (HUD overlay)" if burning else "")


def fireball_signal(view: WorldView, hits: Iterable[Any], *, blocks: float, classes: Iterable[str]) -> Signal | None:
    for h in hits:
        if h.alarm_id in FIREBALL_ALARMS:
            return Signal(Threat.FIREBALL, Sig.PRESENT, h.detail[:60], alarm_id=h.alarm_id, hit=h)
    dets = danger_value(view.detections)
    if dets is None:
        return None
    cls = tuple(classes)
    for d in dets:
        if d.cls.startswith(cls) and d.distance_est is not None and d.distance_est <= blocks:
            return Signal(Threat.FIREBALL, Sig.PRESENT, f"{d.cls.rsplit('.', 1)[-1]} {d.distance_est:.0f} blocks away")
    return Signal(Threat.FIREBALL, Sig.ABSENT)


def aggro_signal(hits: Iterable[Any]) -> Signal | None:
    for h in hits:
        if h.alarm_id in AGGRO_ALARMS:
            return Signal(Threat.AGGRO, Sig.PRESENT, f"{h.mob_class or 'mob'} angry ({h.detail[:40]})", alarm_id=h.alarm_id, hit=h)
    return None


def low_health_signal(view: WorldView, *, enter_hp: float, exit_hp: float) -> Signal | None:
    hud = _hud(view)
    if hud is None or hud.health is None:
        return None
    hp = float(hud.health)
    if hp <= 0:
        return None  # dead: the death handler's business
    if hp < enter_hp:
        return Signal(Threat.LOW_HEALTH, Sig.PRESENT, f"health {hp:g} < {enter_hp:g}, food {hud.hunger if hud.hunger is not None else '?'}")
    return Signal(Threat.LOW_HEALTH, Sig.ABSENT if hp >= exit_hp else Sig.HOLD)


# --- need for thought ------------------------------------------------------------------------------------------------


def screen_signal(view: WorldView) -> Signal | None:
    scr = danger_value(view.screen)
    if scr is None:
        return None
    if scr.screen is ScreenType.UNKNOWN:
        return Signal(Threat.UNKNOWN_SCREEN, Sig.PRESENT, "an unrecognised screen is open")
    if scr.screen is ScreenType.IN_GAME:
        return Signal(Threat.UNKNOWN_SCREEN, Sig.ABSENT)
    return Signal(Threat.UNKNOWN_SCREEN, Sig.HOLD)


STRUCTURE_BLOCKS: dict[str, str] = {
    "minecraft:nether_bricks": "fortress",
    "minecraft:nether_brick_fence": "fortress",
    "minecraft:nether_brick_stairs": "fortress",
    "minecraft:nether_brick_slab": "fortress",
    "minecraft:polished_blackstone_bricks": "bastion",
    "minecraft:cracked_polished_blackstone_bricks": "bastion",
    "minecraft:chiseled_polished_blackstone": "bastion",
    "minecraft:gilded_blackstone": "bastion",
    "minecraft:polished_blackstone_brick_stairs": "bastion",
    "minecraft:polished_blackstone_brick_slab": "bastion",
    "minecraft:polished_blackstone_brick_wall": "bastion",
    "minecraft:end_portal_frame": "stronghold",
    "minecraft:stone_bricks": "stronghold",
    "minecraft:mossy_stone_bricks": "stronghold",
    "minecraft:cracked_stone_bricks": "stronghold",
    "minecraft:infested_stone_bricks": "stronghold",
}
"""F3 targeted-block ids that only generate in one structure kind (1.16.1). Stone bricks also
appear in ruined portals and igloo basements, so they count as a stronghold only below
``STRONGHOLD_MAX_Y`` in the Overworld (the frame block always counts)."""
STRONGHOLD_MAX_Y = 56.0
STRUCTURE_SKILL_GLOBS: dict[str, tuple[str, ...]] = {
    "fortress": ("nether.fortress*", "nether.*blaze*", "nether.*bunker*", "*fortress*"),
    "bastion": ("nether.bastion*", "bastion.*", "*bastion*", "*barter*"),
    "stronghold": ("endgame.*", "*stronghold*", "*portal_room*"),
}
"""A running skill that already works in that structure: entering it is not news."""
STRUCTURE_PHASES: dict[str, tuple[str, ...]] = {
    "fortress": ("fortress",),
    "bastion": ("pearls",),
    "stronghold": ("stronghold", "end_arrival", "dragon"),
}
"""Supervisor phases in which that structure is where the run already is (the plan knows)."""


def structure_kind(block_id: str | None, dim: Any, y: float | None) -> str | None:
    if not block_id:
        return None
    bid = block_id if ":" in block_id else f"minecraft:{block_id}"
    kind = STRUCTURE_BLOCKS.get(bid)
    if kind is None:
        return None
    if kind in ("fortress", "bastion") and dim is not None and dim is not Dimension.NETHER:
        return None
    if kind == "stronghold" and bid != "minecraft:end_portal_frame":
        if dim is not None and dim is not Dimension.OVERWORLD:
            return None
        if y is None or y > STRONGHOLD_MAX_Y:
            return None
    return kind


def structure_signal(view: WorldView) -> Signal | None:
    f3 = _f3(view)
    if f3 is None:
        return None
    y = None if f3.xyz is None else f3.xyz.y
    kind = structure_kind(f3.targeted_block_id, f3.dimension, y)
    if kind is None:
        return None  # nothing structural in view is not evidence of having left it: the episode clears by time
    tb = f3.targeted_block
    at = f"{tb.x},{tb.y},{tb.z}" if tb is not None else "?"
    return Signal(Threat.STRUCTURE, Sig.PRESENT, f"entered a {kind}? {f3.targeted_block_id} at {at}", key=kind, where=f3.xyz)


def item_family(item: str) -> str | None:
    i = item.split(":", 1)[-1]
    if i in ("bucket", "water_bucket", "lava_bucket"):
        return "bucket"
    if i.endswith("_pickaxe"):
        return "pickaxe"
    if i.endswith("_axe"):
        return "axe"
    if i.endswith("_bed"):
        return "bed"
    if i in ("flint_and_steel", "ender_pearl", "ender_eye", "blaze_rod", "shield"):
        return i
    return None


def hotbar_families(view: WorldView) -> tuple[frozenset[str], bool] | None:
    """(item families in the hotbar + offhand, every hotbar slot read). None: no HUD hotbar."""
    hud = _hud(view)
    if hud is None or not hud.hotbar:
        return None
    fams: set[str] = set()
    complete = True
    for sl in (*hud.hotbar, hud.offhand):
        if sl is None:
            continue
        state = getattr(sl.state, "value", sl.state)
        if state == "unknown":
            complete = False
            continue
        if sl.stack is not None:
            f = item_family(sl.stack.item)
            if f is not None:
                fams.add(f)
    return frozenset(fams), complete


def exempt_for(family: str, running: str | None, family_globs: Mapping[str, tuple[str, ...]], all_globs: Iterable[str]) -> bool:
    return matches_any(running, all_globs) or matches_any(running, family_globs.get(family, ()))
