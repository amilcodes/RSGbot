"""``direct.prims``: the hybrid per-step policy's exact primitives as one registered skill
(docs/DIRECT.md), so ``run_skill_call``, the body lease, abort polling, cancellation, key release,
the supervisor's alarms / reflexes and the Commander's interrupt apply to them like to any skill.

One call runs 1-3 primitives in order. Each primitive goes straight to the leased body (mod input
in TRAINING) or, where a verified primitive already exists, to that motor skill:

====================  =====================================================================
``look``              ``motor.look_to`` (closed loop on F3) to facing + delta; REL look without F3
``look_abs``          ``motor.look_to`` (``look_at`` resolved to an absolute yaw / pitch by the planner)
``move``              keys held in chunks of ``chunk_ticks``; hazard gate + damage check between chunks
``attack``            attack held in chunks; damage check between chunks
``mine_target``       ``motor.break_block`` on the F3 targeted block (never underfoot / overhead, lava checks)
``use``               ``motor.use_item`` (refuses pearls, beds, lava buckets, flammables near lava)
``hotbar``            ``body.select_slot``
``inventory``         ``body.open_inventory`` / ``body.close_screen``
``click_slot``        ``body.gui_click``
``drop``              ``body.drop`` (refused when the held item is irreplaceable)
``wait_ticks``        ``body.wait_ticks`` in chunks with abort polling
``craft_item``        ``motor.craft`` (recipe book)
====================  =====================================================================

Hard gates (only where they cannot be wrong): a move whose corridor holds VISIBLE located lava,
or a KNOWN drop deeper than ``drop_limit`` blocks, is refused before the keys go down and
re-checked every chunk (the corridor covers the next chunk at the fastest speed the keys allow
plus a stopping margin); any health loss (against the previous reading, so regeneration cannot
mask a hit) releases every key and ends the call (``direct.damaged``), checked between chunks and
after every primitive, unless the call was decided while the player was already being hurt
(``damage_stop`` False: burning, standing in lava; the call is the response, and stopping it at the
next hit made every remedy impossible: live S2 v5 114939, "hotbar 2; look dpitch=65; use" to pour
water at the feet ended after the look, health 7 -> 3, then death); the health it lost is then
reported in the outcome; ``drop`` is refused unless the held slot is read and not irreplaceable.
A ``mine_target`` whose break let lava out (the motor seals the opening again) says so in the
outcome detail.
Unverified columns do NOT block a move (that over-caution is what made walk_to sneak at 1.3 b/s).

Exactness: timed primitives count the game clock's ticks, not the requested chunk sizes, so the
captures between chunks (world running, keys held) do not stretch ``move ticks=20``; the keys are let
go as soon as the last chunk's ticks are done, before its capture; the outcome detail names the ticks
actually held.

``pillar`` holds jump and use together (the game repeats a held use every 4 ticks) until F3's targeted
block, straight down, is n blocks higher; ``bridge`` backs crouched to the edge, places against the edge
block's side face and checks the targeted block moved one block out, n times.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import math
import os
import re
import time
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.body import KeyState, LookMode, MouseButton
from rsg.core.items import IRREPLACEABLE_ITEMS, SlotState
from rsg.core.observation import HazardKind, ObsChannel, subtitle_key_stem as subtitle_stem
from rsg.core.outcome import Outcome, OutcomeStatus, register_reason_codes
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.core.units import Dimension, wrap_degrees

from .macros import delegate, poll_aborts

SKILL = "direct.prims"

REASONS = {
    "lava_ahead": "the move's corridor holds visible lava (hard gate)",
    "drop_ahead": "the move's corridor holds a known drop deeper than the limit (hard gate)",
    "fire_ahead": "the move's corridor holds visible fire (hard gate: it sets you on fire, 1 HP a second for 8 s)",
    "damaged": "health dropped during the primitive: keys released",
    "no_target": "mine_target: the F3 targeted-block line names no block",
    "target_mismatch": "mine_target: the targeted block is not the expected one",
    "refused_irreplaceable": "drop refused: the held item is irreplaceable",
    "held_unknown": "drop refused: the held slot is not read (could be irreplaceable)",
    "primitive_error": "the body refused or failed the primitive",
    "pillar_no_jump": "pillar: the feet never cleared one block after the jump",
    "pillar_missed": "pillar: the block was not placed under the feet (feet did not rise)",
    "shelter_open": "shelter window=false: a wall or the roof was not placed, the box is open (the rest of the call did not run)",
    "bridge_no_edge_target": "bridge: at the edge, the crosshair does not reach the side face of the block underfoot",
    "bridge_missed": "bridge: the block did not appear in the gap (is a block held?)",
    "low_air": "a dig or break stopped: the air bar is running out underwater",
    "breath_under": "breath_check saw the dragon's breath under the player: the queued actions stop, the way out comes next",
    "no_landing": "landing_strike without a LANDING or PERCHED heard by wait_perch lately: nothing fired (wait_perch first)",
    "bridge_blocked": "bridge: backing up stopped short of the edge (a block at feet or head height on the bridging side)",
    "bridge_dropped": "bridge: the feet went down during the bridge",
    "bridge_knocked": "bridge: knocked up (an arrow or a blast) on the open bridge",
    "bridge_ghast": "bridge: a ghast is heard (its blasts knock players off open bridges)",
    "bridge_too_long": "bridge: a Nether bridge stops 12 blocks out from land (knocked off further out, you land in the lava)",
    "swap_failed": "swap_hands: the key press failed",
    "over_fortress": "bridge refused: a nether fortress lies below the gap (approach it from under, by tunnel)",
    "own_floor": "mine refused: the block under the player's middle (dig a staircase down instead)",
}
register_reason_codes("direct", REASONS)

IRREPLACEABLE_IDS = frozenset(i for i, _v in IRREPLACEABLE_ITEMS)
SPEED_BPS = {"sprint_jump": 7.2, "sprint": 5.7, "walk": 4.4, "sneak": 1.4}  # upper bounds for the corridor length only (never a plan input)
STOP_MARGIN_BLOCKS = 1.5  # momentum after the keys are released plus one capture's latency at sprint speed
TIMED = frozenset({"move", "attack", "wait_ticks"})

PrimName = Literal["look", "look_abs", "move", "attack", "mine_target", "use", "hotbar", "inventory", "click_slot", "drop", "wait_ticks", "craft_item", "sneak", "pillar", "bridge", "tunnel", "stairs", "retrace", "hit", "shelter", "seal", "swap_hands", "fight", "bed_setup", "bed_bomb", "landing_setup", "landing_bomb", "landing_strike", "wait_perch", "goto_cell", "breath_check", "run_in", "pearl_in", "pearl_down", "end_route"]

# The End one-cycle (the user 2026-10-30), relative to the exit fountain's pillar column (x 0, z 0; the same in every
# world) and Y0, the pit floor's block y (the bedrock under the pit, one block below the ground's top). Vanilla 1.16.1
# (source-read) and the oracle benches (live/end/takeoff_bench.py): a perched dragon takes off once it has taken more
# than 50 there, its head jumps 1.1 up as it does and is ~2.5 over and 1.8 up 10 ticks later, then gone; between perches
# the crystals heal it. So a perch gives at most: a first bed kept to 50 or less, one strong bed (the takeoff), one more
# 10 ticks into the takeoff. Layout (live/end/bed_head_search.py, w_search.py, layout_check.py: the head 6.5 out toward
# the stance, its bottom 3.8-4.5 over Y0, the body anywhere within 0.8 of the pillar's centre, the head within 10 degrees
# of the bearing): from the pit cell 2 east 0 south, bed W lies on the ground (foot 5 east 2 south, pillow 6 east: mean
# 43 to the head, over 50 in 17%), bed S floats one block up beside a two-high obsidian column (foot 5 east 0 south,
# clicked on the column top's north face, pillow 6 east: mean 54 perched, ~38 ten ticks into the takeoff), one obsidian
# on the ground at 4 east 0 south shields the stance: each bed costs the player 1 HP (Easy). bed_setup works from the
# ground cell 4 east 2 south (the column's top block needs an eye above it).
END_STANCE = (2, 0)  # the pit cell bed_bomb works from (feet Y0+1)
END_BUILD = (4, 2)  # the ground cell bed_setup works from (feet Y0+2)
END_COLUMN = ((5, 2, 1), (5, 3, 1))  # (dx, dy over Y0, dz): on the ground, bottom first
END_SHIELD = (4, 2, 0)
END_BED_W = ((5, 2, 2), (5, 1, 2), (5.5, 2.0, 2.5))  # (foot cell, the block clicked, the click point): on the ground
END_BED_S = ((5, 3, 0), (5, 3, 1), (5.5, 3.75, 1.0))  # floating, clicked on the column top's north face (high: a fire
# on the shield below the ray is cleared)
DRAGON_GROWL = "entity.ender_dragon.growl"  # vanilla plays it as the perched dragon roars at a player within 20 blocks
DRAGON_SHOOT = "entity.ender_dragon.shoot"  # a fireball on its way
FIREBALL_BURST = ("entity.dragon_fireball.explode", "entity.generic.explode")  # where it burst (heard within 16 blocks):
# its cloud forms there, or at the feet of a player within 4 blocks of it, and hurts only from 20 ticks on (the cloud's
# wait time). 1.16.1 gives the burst the shared "Explosion" subtitle: the pixel reader has no unique key for it, only the
# subtitle's stem; while waiting in the End it is the fireball (beds go off in bed_bomb)
DRAGON_FLAP = "entity.ender_dragon.flap"  # its wingbeat: every 10 ticks while it sits, every 30-55 in flight (heard ~80 out)
PERCH_POLLS = 3  # polls in a row (WAIT_PERCH_CHUNK apart) on which a perch sound was replayed
LANDING_FLAP_TICKS = (12, 28)  # a LANDING dragon beats its wings every 16-26 ticks (1.16.1 flapTime 0.2/(10v+1)*2^vy as
# it slows over the fountain; flight 30-55, sitting 10): two intervals in a row in this band say it is coming down
WAIT_PERCH_CHUNK = 10
END_BED_GAP_TICKS = 10
BREATH_PITCH = 50.0  # breath_check's ground views: a few blocks out each way (the End look band allows it)
BREATH_MIN = 0.004  # the share of a view in breath magenta that counts as a cloud there
USE_STILL_TICKS = 10  # a use this long in the End (eating: 35) first looks straight down for breath
BED_MISS_HP = 20.0  # a first bed taking less than this missed the head (under it: 33-60; a body part: ~8)
# The landing strike (research loop 2026-11-08, docs/END_RESEARCH.md): beds that go off while the dragon is still
# LANDING are not counted toward the 50 that sends a sitting dragon off, and each blast's knockback holds it in the
# landing; fired as its head comes back within ~4.5 of a bed floating beside the pillar's top bedrock, 6-7 beds killed
# it in 30 of 30 bench landings (E4, E2c). The stance: pit cell LAND_STANCE behind a 2-high obsidian wall (2-3 a bed).
PEARL_DOWN_WAIT_TICKS = 140  # pearl_down falls on up to 7 s for the ground to come into F3's reach (a launch to y 120+)
LAND_STANCE = (1, 2)  # the pit cell the strike works from (feet Y0+1), 1 east and 2 south of the pillar
LAND_RIM = (2, 2)  # the rim cell (one up) run_in centres on before stepping west down into LAND_STANCE, clear of the wall
LAND_BACK = 0.65  # stand this far into the cell (its back, against the ring): the rays over the wall need the room
LAND_LOOK = (166.0, -42.0)  # the strike's watch view from the stance (the pillar's top in the crosshair): the detector's
# training view (bench frames, yaw 166 pitch -42 from 1.5, 2.5)
LAND_WALL = ((1, 1, 1), (1, 2, 1))  # (dx, dy over Y0, dz), bottom first: the wall in the pit cell north of the stance
LAND_BED = ((1, 4, 0), (0, 4, 0), (1.0, 4.5, 0.5), (1, 4, -1))  # (foot cell, the block clicked: the pillar's top bedrock,
# the click point on its east face, the head half): clicked facing north, its head half goes 1 east, 1 north of the pillar
"""The dragon's hurt cooldown: a blast this many ticks after the last counts in full (sooner, only what it does over the
last). Vanilla also sends a sitting dragon off its perch once it has taken more than 50 there (live 2026-10-30 END-6:
162 -> 123 at bed 2, 4 at bed 3 ~20 ticks later): the beds go off as fast as the cooldown allows."""
GOTO_MAX = 16.0  # goto_cell walks at most this far (it is for the last steps onto an exact cell)
STRIKE_EAR_TICKS = 600  # landing_strike fires only within this many ticks of wait_perch's LANDING / PERCHED (or a hit)
FAST_COVER_TOL = 0.12  # the fast re-arm fires only this close to the covered spot (else landing_bomb steps back first)
END_ROUTE_TO = (22, 12)  # end_route's default end: 22 east and 12 south of the pillar, off the tower line, ~25 out
END_ROUTE_Z = 12  # the route's east-west line: off z 0, where an obsidian tower always stands ~42 east of the pillar
END_ROUTE_CHUNK = 10  # blocks walked per goto_cell along a leg
END_ROUTE_STEPS = 40  # walks, bridges and climbs in one end_route call at most
PILLAR_SETTLE_READS = 8  # pillar waits (crouched, 2 ticks a read) at most this many reads for a knockback to die out
GOTO_TAP_MAX = 1.5  # goto_cell's last steps onto the cell go by one-tick taps from this close (no look-ahead)
GOTO_TOL = 0.18  # within this of the cell's centre: the 0.6-wide body then lies inside the cell, so it drops into a pit
# cell instead of hanging on the edge of the next one (sim: at x 2.73 the player stood on the fountain's ring, not in the pit)  # a bed blast only hurts the dragon half a second or more after the last one

END_LANE = ((6, -6), (1, -5), (1, -1), END_STANCE)  # run_in's way into the pit: north of the bed blasts, onto the bedrock
# ring at x 1 z -3, down into the bowl, then the stance (live 2026-10-30 END-11 and END-13: the blasts crater the end
# stone east of the ring 2-3 blocks down, under a ring the old way in then could not climb)
PEARL_SPEED, PEARL_DRAG, PEARL_GRAVITY = 1.5, 0.99, 0.03  # vanilla 1.16.1 ThrownEnderPearl (ThrownItemEntity, setProperties 1.5)
PEARL_PITCHES = (-86.0, -60.0)  # pearl_in: steep lobs only (a flat throw crosses the perched head: an entity hit teleports you to it)
PEARL_TARGET = (2.5, 1.0, 0.5)  # (x, height over Y0, z): the pit stance's floor, where the pearl puts the feet
END_Y0_GUESS = 62  # the fountain's pit floor height when bed_setup has not read it (the island top is ~62-64)


def pearl_landing(x: float, eye_y: float, z: float, yaw: float, pitch: float, floor_y: float, max_ticks: int = 200) -> tuple[float, float, float] | None:
    """Where a pearl thrown from the eye at (x, eye_y, z) with this yaw/pitch (F3 degrees) comes down through the height
    ``floor_y`` (vanilla 1.16.1: spawned at eye - 0.1, speed 1.5, each tick moved, then drag 0.99 and gravity 0.03), with
    the tick it lands; None if it never comes down to it."""
    yr, pr = math.radians(yaw), math.radians(pitch)
    vx, vy, vz = -math.sin(yr) * math.cos(pr) * PEARL_SPEED, -math.sin(pr) * PEARL_SPEED, math.cos(yr) * math.cos(pr) * PEARL_SPEED
    px, py, pz = x, eye_y - 0.1, z
    for t in range(1, max_ticks + 1):
        nx, ny, nz = px + vx, py + vy, pz + vz
        if vy < 0 and ny <= floor_y <= py:
            f = (py - floor_y) / (py - ny)
            return px + vx * f, float(t), pz + vz * f
        px, py, pz = nx, ny, nz
        vx, vy, vz = vx * PEARL_DRAG, vy * PEARL_DRAG - PEARL_GRAVITY, vz * PEARL_DRAG
    return None


def probe_moved(positions: list[Any]) -> bool:
    """Whether a look-ahead's reads were unsteady: the feet moved more than PROBE_MOVED (on any axis) across them, or
    stood between whole-block heights (in the air: a jump, a step-up or a knockback hop; on a slab or soul sand too, which
    costs only a second look). Live 2026-11-07 END-21: the sprint jumped a one-block step and the next look-ahead, read
    from the top of the jump (y 61.753) with the world frozen, judged flat end stone a drop; the escape died in the cloud."""
    if len(positions) >= 2 and any(max(v) - min(v) > PROBE_MOVED for v in zip(*((float(p.x), float(p.y), float(p.z)) for p in positions))):
        return True
    return any(abs(float(p.y) - round(float(p.y))) > 0.01 for p in positions)


def near_fountain(pos: Any, y0: float | None = None) -> bool:
    """True when ``pos`` (in the End) is within FOUNTAIN_ZONE of the pillar axis and at most FOUNTAIN_ZONE_RISE above the pit
    floor (``y0``, or END_Y0_GUESS before bed_setup read it): the ground there has no void under it."""
    if pos is None:
        return False
    floor = float(y0) if y0 is not None else float(END_Y0_GUESS)
    return math.hypot(float(pos.x), float(pos.z)) <= FOUNTAIN_ZONE and float(pos.y) <= floor + FOUNTAIN_ZONE_RISE


def pearl_aim(x: float, eye_y: float, z: float, tx: float, ty: float, tz: float) -> tuple[float, float, float, float] | None:
    """(yaw, pitch, miss in blocks, flight ticks) of the steepest lob in PEARL_PITCHES that lands nearest (tx, ty, tz); None
    when none comes within 1.5 blocks (too far for a lob)."""
    yaw = math.degrees(math.atan2(-(tx - x), tz - z))
    best = None
    lo, hi = PEARL_PITCHES
    p = lo
    while p <= hi + 1e-9:
        land = pearl_landing(x, eye_y, z, yaw, p, ty)
        if land is not None:
            miss = math.hypot(land[0] - tx, land[2] - tz)
            if best is None or miss < best[2] - 1e-6:
                best = (yaw, p, miss, land[1])
        p += 0.1
    return best if best is not None and best[2] <= 1.5 else None


RUN_IN_MAX = 40.0  # run_in sets off from at most this far from its first leg (the watch spot is 25-30 out)
RUN_IN_CLIMBS = 2  # one-block pillar steps run_in may take to climb out of dips on its way in
RUN_IN_CLIMB_MIN_R = 5.0  # never that near the pillar (the ring and the pit: a perched dragon's wings shove a player off a block)
CLIMB_BLOCKS = ("minecraft:cobblestone", "minecraft:end_stone", "minecraft:netherrack", "minecraft:stone", "minecraft:dirt")


def fight_tracker(skill: Any) -> Any:
    """The process's one fight tracker (SAM 2 loads once)."""
    t = skill.__dict__.get("_fight_tracker")
    if t is None:
        from .fight import SamTracker

        t = skill.__dict__["_fight_tracker"] = SamTracker()
    return t


def breath_fraction(pixels: Any) -> float:
    """The share of a frame's world view (the boss bar's band at the top and the hotbar's at the bottom left out) in the
    dragon's breath magenta: its particles read R and B 140+ with G under 110 (live END-12 death frame: BGR ~(184-233,
    0-109, 193-206)); nothing else on the island is that colour (end stone pale yellow, obsidian near black)."""
    import numpy as np

    h = pixels.shape[0]
    band = pixels[int(h * 0.08): int(h * 0.86)]
    b, g, r = (band[..., i].astype(np.int16) for i in range(3))
    m = (r > 140) & (b > 140) & (g < 110) & (r - g > 70) & (b - g > 70)
    return float(m.mean()) if m.size else 0.0


class PrimAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    do: PrimName
    dyaw: float | None = Field(None, ge=-180.0, le=180.0)
    dpitch: float | None = Field(None, ge=-90.0, le=90.0)
    yaw: float | None = Field(None, ge=-180.0, le=180.0)
    pitch: float | None = Field(None, ge=-90.0, le=90.0)
    keys: tuple[str, ...] = ()
    ticks: int | None = Field(None, ge=1, le=12000)  # each action's own menu bound is tighter (wait_ticks: a night)
    expect: str | None = None
    slot: int | None = Field(None, ge=0, le=89)
    action: Literal["open", "close"] | None = None
    button: Literal["left", "right"] | None = None
    shift: bool = False
    stack: bool = False
    item: str | None = None
    n: int | None = Field(None, ge=1, le=64)
    dy: int | None = Field(None, ge=-64, le=64)  # stairs
    on: bool | None = None  # sneak
    gap: int | None = Field(None, ge=1, le=60)  # hit: ticks between clicks
    window: bool | None = None  # shelter
    roof: bool | None = None  # shelter
    style: Literal["shield", "aggressive"] | None = None  # fight
    flee_hp: int | None = Field(None, ge=0, le=19)  # fight: stop at this health or lower
    mob: str | None = Field(None, max_length=40)  # fight: the mob's type (zombie, blaze, cow ...): its real size and how it moves
    box_w: float | None = Field(None, gt=0.0, le=1.0)  # fight: the mob's box as fractions of the image (box=)
    box_h: float | None = Field(None, gt=0.0, le=1.0)
    slots: tuple[int, ...] = ()  # bed_bomb: the hotbar slots (0-8) that hold beds, as the model saw them
    x: int | None = Field(None, ge=-30_000_000, le=30_000_000)  # goto_cell: the cell
    z: int | None = Field(None, ge=-30_000_000, le=30_000_000)

    def label(self) -> str:
        bits = [self.do]
        for k in ("dyaw", "dpitch", "yaw", "pitch", "ticks", "slot", "action", "item", "n", "dy"):
            v = getattr(self, k)
            if v is not None:
                bits.append(f"{k}={v:g}" if isinstance(v, float) else f"{k}={v}")
        if self.keys:
            bits.append("keys=" + ",".join(self.keys))
        return " ".join(bits)


class PrimsParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    actions: list[PrimAction] = Field(min_length=1, max_length=3)
    hazard_gate: bool = True
    drop_limit: int = Field(3, ge=1, le=10)
    chunk_ticks: int = Field(5, ge=1, le=20)
    damage_stop: bool = True
    """A health loss ends the call (``direct.damaged``). False: decided while already being hurt (see the module doc)."""
    sneak_mode: bool = False
    """Crouch mode at the start of the call (the planner keeps it across calls; a ``sneak`` action changes it)."""


SNEAK_BRAKE_TICKS = 8
"""Ticks a crouched move holds the crouch with no movement key before it hands back: on the ground the velocity decays by
0.546 a tick and vanilla zeroes it under 0.003, so from the crouched walking speed (~0.065 blocks a tick) it is exactly
0 after 6. Live 2026-10-22: after 3 brake ticks a crouched move pressed against an edge kept ~0.01 a tick; the next
action opened the inventory, which lets go of every key (the crouch too), the leftover drift carried the player 0.005
blocks off the corner it hung on, and it fell 18 blocks."""
MOVE_SEGMENT_TICKS = 40
BRIDGE_BELOW_PITCHES = (89.5,)  # straight down from the edge, where the crouched eye is over the gap
BRIDGE_BELOW_EVERY = 4  # blocks between those looks
NETHER_BRIDGE_MAX = 12
"""Blocks out from land a bridge in the Nether may reach (counted along the bridge's own blocks, across calls and turns).
Live 2026-10-27/28 EC2 i1: four deaths knocked off long bridges over the lava sea (ghast fireballs, a skeleton's arrow),
the last 23 blocks out after the ghast guard had stopped it: the walk back was the exposure. The route guide and the
ghast guard alone did not keep the pilot off them."""
FORTRESS_BLOCKS = ("nether_brick",)  # nether_bricks, nether_brick_fence, nether_brick_stairs, nether_brick_slab
"""A bridge over a nether fortress is refused: the user 2026-10-22, after two deaths on and over fortress roofs
(skeletons and wither skeletons shoot the player off open bridges): "approach from under and mine from under". Live
attempt 193017 bridged 20 blocks above a fortress courtyard and pillared up into skeleton fire, then died."""
PROBE_PITCH = 15.0
PROBE_PITCHES = (69.7, 49.2, 35.2, 26.8, 21.6, 17.9, 15.4)  # level ground at ~0.6, 1.4, 2.3, 3.2, 4.1, 5.0, 5.9 blocks: < 1 apart
STEP = "step"  # _near_ground: a one-block step ahead (a jump climbs it)
STEP_NOTE = "a one-block step ahead: jumped onto it"
MOVE_REST_PITCH = 10.0  # the least downward pitch a probed move leaves the view at
END_LOOK_BAND = float(os.environ.get("RSG_END_LOOK_BAND", "20"))  # 0: no band (a carved pumpkin is worn: no enderman look
# angers them; the user 2026-11-06 "assume pumpkin head")
"""In the End no look rests within this many degrees of level: endermen stand all over the island, and vanilla counts a
stare when the crosshair passes within ~4 degrees (10 blocks) to ~2 (40 blocks) of an enderman's eyes, about a block
above the player's, with nothing between. A look into the band goes to this pitch down instead (the horizon stays in
the upper part of the frame); looks up past it (the dragon in the air) are untouched."""


def heard_lines(s: Any) -> tuple[Any, ...]:
    """The subtitle lines a snapshot read, even from a reading capped below the confidence floor. The reader keeps only
    exact lines and caps the whole reading when another entry in the box was unreadable (the absence of a sound is then
    unproven), and Snapshot.subtitles drops a capped reading: for spotting a sound the lines present are sure (live
    2026-11-07 END-44, END-46: wait_perch heard almost nothing all night while the box read "Dragon flaps" exactly)."""
    with contextlib.suppress(Exception):
        rd = s.reading(ObsChannel.SUBTITLES)
        if getattr(rd, "known", False) and rd.value is not None:
            return tuple(rd.value)
    return tuple(getattr(s, "subtitles", None) or ())


async def shot_heard(mc: Any, max_age: float = 0.8) -> str | None:
    """The subtitle text of a fresh dragon shot or a fireball burst nearby (the burst shares 1.16.1's 'Explosion'), else
    None: one full read (the motor fast path may not carry subtitles)."""
    with contextlib.suppress(Exception):
        s = await mc.snap()
        for line in heard_lines(s):
            age = getattr(line, "age_s", None)
            if age is not None and age > max_age:
                continue
            key = subtitle_stem(line.key) if getattr(line, "key", None) else ""
            stem = subtitle_stem(line.stem) if getattr(line, "stem", None) else ""
            if key.startswith(DRAGON_SHOOT) or key.startswith(FIREBALL_BURST) or stem.startswith(FIREBALL_BURST):
                return str(line.text)
    return None


def end_pitch(pitch: float, dimension: Any) -> float:
    """``pitch`` moved out of the End's level band (END_LOOK_BAND): down to the band's edge."""
    if dimension is Dimension.END and END_LOOK_BAND > 0 and -END_LOOK_BAND < pitch < END_LOOK_BAND:
        return END_LOOK_BAND
    return pitch
LAVA_CHECKS = 3  # frame lava readings a move start may check with an F3 look
PROBE_COARSE = (69.7, 35.2, 21.6, 15.4)  # level ground under all four: the path is verified without the rest
"""Uncrouched forward walks look along the path at this pitch before each stretch: from the 1.62 eye height the ray meets
level ground ~6 blocks ahead, so a drop or lava closer than that shows in F3's targeted block / fluid."""
PROBE_SEG_SPRINT = 20  # ~5.6 blocks sprinting: inside the probe's reach
PROBE_SEG_WALK = 26  # ~5.6 blocks walking
PROBE_MIN_TICKS = 1
"""Uncrouched forward moves at least this long look along the path first (the looks are frozen reads: wall time, no game
time). Live 2026-10-22: an 8-tick step into a 1x1 hole the model took for a 3-block drop went down a 25-block shaft, the
fourth fall of the night; under 10 ticks no move was looked along. A step down of up to PROBE_DROP still goes."""
PROBE_DROP = 3  # a step down of up to this many blocks is ground, not a drop
END_ESCAPE_DROP = 6
FIREBALL_DODGE_TICKS = 100  # a move this soon after wait_perch heard a fireball is an escape too
PROBE_MOVED = 0.05  # blocks: feet that moved more than this between a look-ahead's looks make its reads disagree
PROBE_RETRIES = 2  # ...and it is taken again from the ground at most this many times before its drop stands
FOUNTAIN_ZONE = 48.0  # blocks from the End's pillar axis inside which an escape needs no gap look-ahead: inside the ring of
# obsidian towers (~42 out) the island's surface has no void and only small steps, and a fall there costs less than one
# second in a cloud (2026-11-07: END-19 by the ring, END-20's run_in 13.4 out and END-21's escape 31 out were all stopped
# DROP AHEAD on open ground, in a cloud; END-19 and END-21 died of it)
ESCAPE_BLIND_TICKS = 30  # ...and only for an escape's first this many ticks (a sprint covers ~8 blocks: out of any cloud)
FOUNTAIN_ZONE_RISE = 10  # ...while the feet are at most this far above the pit floor (a jump included; higher, a column)
"""In the End, a move decided while being hurt (an escape: dragon's breath does ~6 a second) steps down this far onto ground
it can see (~3 HP of fall) instead of stopping at PROBE_DROP; the void (no ground in view) still stops it (live 2026-10-30
END-2: out of a buried platform's staircase into a fireball's cloud, the sideways sprint stopped at a 4-block drop after
1.9 blocks, and the player died in the cloud, 20 -> 0)."""
PROBE_MARGIN = 1.0  # stop this far short of the farthest ground the probe saw
PROBE_UNDER_PITCH = 88.0  # the look under the player's middle before a standing move sets off
LAVA_ESCAPE_TICKS = 12  # back + jump out of lava on contact (~2.5 blocks)
EYE = 1.62  # standing eye height (the look-ahead runs on standing moves only)
SHIELD_HANDS = ("*_axe", "*_sword", "*_pickaxe", "*_shovel", "*_hoe", "minecraft:stick")  # held, use falls to the offhand
ROOF_JUMP_EYE = 1.1  # how far the eye rises by the 4th tick of a jump (the game's use repeat)
ROOF_JUMP_TICKS = 9  # jump with use held: the repeats at ticks 4 and 8 land near the top of the jump
ROOF_LAND_TICKS = 8
SNEAK_EYE = 1.27  # crouching eye height (1.16)
SHELTER_USE_REPEAT = 4  # ticks between the game's repeats of a held use
SHELTER_TURN_TICKS = 2  # ticks for a sweep turn to show before its click
SHELTER_NUDGES = 6  # crouched 1-tick steps toward the cell centre at most
SHELTER_CENTRE_TOL = 0.15  # blocks off the cell centre before shelter steps back to it (the body is 0.6 wide)
SHELTER_NO_CLICK = ("chest", "barrel", "furnace", "crafting", "door", "gate", "bed", "anchor", "lever", "button", "table", "anvil")
SHELTER_BLOCKS = ("minecraft:cobblestone", "minecraft:netherrack", "minecraft:blackstone", "minecraft:basalt", "minecraft:stone", "minecraft:dirt")
DIG_WATCH_S = 0.25  # how often a running tunnel / stairs checks the live view for hits and lava
LOW_AIR_STOP = 4  # air bubbles (0..10): under this a running dig or break stops (the low-air alarm's threshold)
TUNNEL_FILLS = 4  # floor holes one tunnel call fills before it gives up
FILL_BLOCKS = frozenset({"minecraft:cobblestone", "minecraft:netherrack", "minecraft:blackstone", "minecraft:basalt", "minecraft:dirt", "minecraft:stone", "minecraft:cobbled_deepslate", "minecraft:end_stone"})
MOVE_BLOCKED_BLOCKS = 0.15  # a probed stretch that covers less than this ran into something
PILLAR_PRESS_TICKS = 7
PILLAR_CYCLE_TICKS = 14
"""Pillar timing: jump + use down for ticks 0-6 (the held use fires at 0 and 4; at 4 the feet are ~1.17 up, clear of
the block), both up before the landing at ~11 so no second jump starts; the next cycle starts standing on the block."""
"""An ungated move holds its keys this long at most between reads (each read stops the player ~0.6 s)."""
"""A crouched move ends with forward released and sneak still held this long, so the slide stops at an edge before sneak
lets go (live 2026-10-11 KIT_to_pearls 143422: sneak released with forward momentum slid the player 0.1 block off a
basalt ledge in the Nether, a 20-block fall). About 0.15 s of game time, only on crouched moves."""


def heading_of(facing_yaw: float, keys: tuple[str, ...]) -> float | None:
    """F3 yaw of the horizontal motion the held keys produce (None: no horizontal motion).
    Facing south (yaw 0), the left hand points east (yaw -90)."""
    vx = vz = 0.0
    for k, off in (("forward", 0.0), ("back", 180.0), ("left", -90.0), ("right", 90.0)):
        if k in keys:
            r = math.radians(facing_yaw + off)
            vx += -math.sin(r)
            vz += math.cos(r)
    if abs(vx) < 1e-9 and abs(vz) < 1e-9:
        return None
    return wrap_degrees(math.degrees(math.atan2(-vx, vz)))


def corridor_hit(px: float, pz: float, heading: float, length: float, qx: float, qz: float, *, half_width: float = 1.3, behind: float = 0.5) -> bool:
    """Whether point (qx, qz) lies in the corridor of ``length`` blocks from (px, pz) along ``heading``."""
    r = math.radians(heading)
    ux, uz = -math.sin(r), math.cos(r)
    dx, dz = qx - px, qz - pz
    along = dx * ux + dz * uz
    lateral = abs(dx * uz - dz * ux)
    return -behind <= along <= length and lateral <= half_width


def corridor_length(keys: tuple[str, ...], ticks: int) -> float:
    """Blocks the gate checks ahead for the next ``ticks``: the fastest speed the keys allow, plus the stopping margin."""
    if "sneak" in keys:
        speed = SPEED_BPS["sneak"]
    elif "sprint" in keys:
        speed = SPEED_BPS["sprint_jump"] if "jump" in keys else SPEED_BPS["sprint"]
    else:
        speed = SPEED_BPS["walk"]
    return speed * ticks / 20.0 + STOP_MARGIN_BLOCKS


CARDINAL_MARGIN_DEG = 12.0  # a facing this close to a diagonal is ambiguous for the axis-bound actions


def cardinal(yaw: float) -> float | None:
    """The cardinal yaw (0, 90, 180 or -90) an axis-bound action (bridge, tunnel, stairs) runs along, or None when the
    facing is within CARDINAL_MARGIN_DEG of a diagonal (live 2026-10-16 run 9: stairs from a yaw of -135, meant as
    north-east, rounded to north and dug toward a lava lake)."""
    y = wrap_degrees(yaw)
    off = abs((y % 90.0) - 45.0)
    if off < CARDINAL_MARGIN_DEG:
        return None
    t = math.floor(y / 90.0 + 0.5) * 90.0
    return -90.0 if t == 270.0 else 180.0 if t in (-180.0, 180.0) else t


DIG_PICK_ORDER = ("stone", "wooden", "iron", "diamond", "netherite", "golden")
"""Pickaxes for netherrack cuts, cheapest first: every pickaxe breaks netherrack in a tick or two, and the iron one is the
only kit tool that mines gold blocks (bastion gold for barters), so the cuts wear the stone one down first."""


def dig_pickaxe(hotbar: Any) -> str | None:
    have: dict[str, str] = {}
    for r in hotbar or ():
        item = str(getattr(getattr(r, "stack", None), "item", "") or "")
        if item.endswith("_pickaxe"):
            have[item.removeprefix("minecraft:").split("_")[0]] = item
    return next((have[t] for t in DIG_PICK_ORDER if t in have), None)


WEAR_ITEMS = ("_pickaxe", "_axe", "_sword", "_shovel", "_hoe", "shield", "bow", "flint_and_steel", "shears", "fishing_rod", "bucket")
"""Held items a cut by hand must not use: tools and weapons wear (a sword 2 a block), the rest are kept out of the way."""
HAND_CUT_TRIES = 2
"""Times a tunnel or staircase goes on after its pickaxe broke (with the next one, else by hand)."""


def bare_hand_slot(hotbar: Any) -> int | None:
    """A hotbar index to dig by hand with: an empty slot, else one holding nothing that wears (blocks, food), else None.
    Live 2026-10-26 i2: its last pickaxe broke in the Nether; tunnel and stairs then stopped on the missing pickaxe, and
    the pilot cut ~140 blocks of netherrack one mine_target per block (3 decisions a cell) though the hand breaks
    netherrack in 2 s."""
    rows = list(hotbar or ())
    for want_empty in (True, False):
        for i, r in enumerate(rows):
            item = str(getattr(getattr(r, "stack", None), "item", "") or "")
            if (not item) == want_empty and (want_empty or not any(k in item for k in WEAR_ITEMS)):
                return i
    return None


async def hand_or_pickaxe(ctx: SkillContext, mc: Any, s: Any) -> str | None:
    """The cheapest hotbar pickaxe, or None after selecting a bare-hand slot (:func:`bare_hand_slot`) when there is none."""
    tool = dig_pickaxe(getattr(s, "hotbar", None))
    if tool is None and (idx := bare_hand_slot(getattr(s, "hotbar", None))) is not None and getattr(s, "selected_slot", None) != idx:
        await mc.ensure_running()
        await ctx.body.select_slot(idx)
    return tool


GROUND_PLANTS = ("warped_roots", "crimson_roots", "nether_sprouts", "warped_fungus", "crimson_fungus", "twisting_vines",
                 ":grass", ":fern", "dead_bush", "_mushroom")
"""Plants that grow on a solid block and have an outline but no collision (not weeping vines: they hang from a ceiling)."""


COLUMN_PLANTS = ("twisting_vines",)
"""Ground plants that grow up in columns out of holes: the block under the one a ray hits may be more of the plant over
a drop, so the ground there is not verified (live 2026-10-29 EC2 i2: a forward walk read twisting vines over a gap as
floor and fell 7 blocks, 19 -> 15; a ghast's third fireball then killed it at 3)."""


def column_plant(block_id: Any) -> bool:
    b = str(block_id or "")
    return bool(b) and any(g in b for g in COLUMN_PLANTS)


def own_floor(s: Any) -> str | None:
    """Why a break of F3's targeted block is refused when it is the block under the player's middle (None otherwise): the
    fall goes as deep as whatever lies under it, unseen (live 2026-10-30 EC2 i2: atop a netherrack column over a pit it
    mined the block it stood on and fell 10 blocks, 19 -> 11, with no food to heal; the next fall then killed it)."""
    pos, tb = getattr(s, "position", None), getattr(s, "targeted_block", None)
    if pos is None or tb is None:
        return None
    if (tb.x, tb.y, tb.z) != (math.floor(pos.x), math.floor(pos.y + 1e-6) - 1, math.floor(pos.z)):
        return None
    return (f"{tb.x},{tb.y},{tb.z} is the block you stand on: breaking it drops you onto whatever is under it, unseen. To go "
            "down, dig a staircase (stairs dy=-N): it checks below every step")


def ground_plant(block_id: Any) -> bool:
    """Whether F3's targeted block is a plant standing on the ground (live 2026-10-17 pearls run 6: warped roots and
    sprouts on forest floor read as walls, so walks ran in short checked steps, a 40-tick walk using 29 s IGT)."""
    b = str(block_id or "")
    return bool(b) and "weeping" not in b and "tall_grass" not in b and any(g in b for g in GROUND_PLANTS)


INSTANT_ACTIONS = ("look", "look_abs", "look_at", "hotbar")  # a tick or two each: a lead-in to the action after it
RESPONSE_LOSS_LIMIT = 6.0  # a call decided while hurt still stops after losing this much more health in it
LONG_WAIT_TICKS = 1200  # wait_ticks above this reads once a game second (see the chunk loop)
RETRACE_NEAR = 0.7  # a trail point is reached within this many blocks (horizontally)
RETRACE_DROP = 0.6  # a retrace step ending this far below both its start and its trail point stops the retrace
RETRACE_PITCH = 15.0  # the view while walking back: the way ahead and the ground just in front
RETRACE_SPEED = 0.2  # blocks per tick walking toward a point, a little under the 0.23 of flat ground
RETRACE_CROUCH_SPEED = 0.06  # crouched (1.3 blocks a second)
SEAL_CLEAR = 0.32  # seal: the body's half width (0.3) and a margin, clear of the cell it plugs
RETRACE_TRIES = 3  # walks toward one point before the way counts as blocked


def retrace_waypoints(trail: list[Any], pos: Any, n: float) -> list[tuple[float, float, float]]:
    """Points of the breadcrumb trail (``(t, x, y, z)``, oldest first) back from ``pos``, newest first, until about
    ``n`` blocks of path are covered; points within RETRACE_NEAR of the previous one are skipped."""
    out: list[tuple[float, float, float]] = []
    here = (float(pos.x), float(pos.y), float(pos.z))
    walked = 0.0
    for sample in reversed(trail):
        pt = (float(sample[1]), float(sample[2]), float(sample[3]))
        d = math.dist(here, pt)
        if d < RETRACE_NEAR:
            continue
        out.append(pt)
        walked += d
        here = pt
        if walked >= n - 0.5:
            break
    return out


RETRACE_CHAIN_NEAR = 3.0
"""A retrace started within this many blocks of where the last one ended continues it (:func:`retrace_base`)."""


def retrace_base(trail: list[Any], seg0: int, pos: Any, chain: tuple[int, int, tuple[float, float, float]] | None) -> tuple[list[Any], int]:
    """The trail a retrace walks back along, and the trail length that marks where its chain began. A retrace laid down
    trail points of its own (newest last); a second one from where the first ended would follow those back to where the
    first began (live 2026-10-29 EC2 i1: the first retrace climbed its stairs out of a lava flow, the second walked it
    straight back down into the lava, 15 -> 7, dead). So a retrace that starts where the last ended (``chain``: segment
    start, trail length when the chain began, where the last retrace ended) walks back along the trail from before the
    chain, from its point nearest the player."""
    here = (float(pos.x), float(pos.y), float(pos.z))
    floor = len(trail)
    if chain is not None and chain[0] == seg0 and math.dist(chain[2], here) <= RETRACE_CHAIN_NEAR:
        floor = min(chain[1], len(trail))
    base = list(trail[seg0:floor])
    if floor < len(trail) and base:
        j = min(range(len(base)), key=lambda i: math.dist((float(base[i][1]), float(base[i][2]), float(base[i][3])), here))
        base = base[: j + 1]
    return base, floor


def eye_height(mc: Any) -> float:
    """The eye height of the stance the body holds now (crouched 1.27, standing 1.62): ray geometry needs the real eye
    (live 2026-10-19 RSG-2: look-ahead stops with the player crouched while the geometry assumed standing)."""
    sneaking = bool(getattr(mc, "sneak_held", False))
    facts = getattr(mc, "facts", None)
    with contextlib.suppress(Exception):
        if facts is not None:
            return float(facts.eye_height_for(sneaking))
    return SNEAK_EYE if sneaking else EYE


def top_face_hit(s: Any, tb: Any, eye: float = EYE) -> bool:
    """Whether the crosshair ray of snapshot ``s`` meets the targeted block ``tb`` on its top face: the point where the ray
    crosses the block's top plane lies inside the block's footprint. F3 names the block a ray hits, not the face; a side
    face is a wall, or the far side of a gap the ray passed over (live 2026-10-16 run 15: such a hit read as ground and a
    walk fell 10 blocks)."""
    pos, fac = getattr(s, "position", None), getattr(s, "facing", None)
    if pos is None or fac is None or tb is None or fac.pitch <= 0.5:
        return False
    h = pos.y + eye - (tb.y + 1)
    if h <= 0:
        return False
    t = h / math.tan(math.radians(float(fac.pitch)))
    yaw = math.radians(float(fac.yaw))
    px, pz = pos.x - math.sin(yaw) * t, pos.z + math.cos(yaw) * t
    e = 0.06
    return tb.x - e <= px <= tb.x + 1 + e and tb.z - e <= pz <= tb.z + 1 + e


def aim_top_face(pos: Any, support: tuple[int, int, int], eye: float = EYE) -> tuple[float, float]:
    """Yaw and pitch from an eye ``eye`` above the feet at ``pos`` to the centre of the top face of block ``support``."""
    dx, dy, dz = support[0] + 0.5 - pos.x, support[1] + 1.0 - (pos.y + eye), support[2] + 0.5 - pos.z
    return math.degrees(math.atan2(-dx, dz)), math.degrees(math.atan2(-dy, math.hypot(dx, dz)))


def shelter_count(s: Any, item: str) -> int | None:
    """How many of ``item`` the hotbar holds in snapshot ``s`` (None when unread)."""
    fn = getattr(s, "hotbar_count", None)
    if not callable(fn):
        return None
    with contextlib.suppress(Exception):
        return fn(item)
    return None


BOAT_REACH = 5.0  # BoatItem.use rays 5 blocks from the eye; F3's targeted block reaches 20


async def boat_out_of_reach(mc: Any) -> str | None:
    """With a boat held, why a use would place nothing: the crosshair's block lies beyond the boat's 5-block ray (live
    2026-10-17 pearls runs 3 and 5: boats aimed at ground 5-6 blocks off, read off F3, placed nothing)."""
    with contextlib.suppress(Exception):
        s = await frozen_snap(mc)
        held = s.held_item()
        tb, pos = s.targeted_block, s.position
        if held and held.endswith("_boat") and tb is not None and pos is not None:
            d = math.dist((tb.x + 0.5, tb.y + 1.0, tb.z + 0.5), (pos.x, pos.y + EYE, pos.z))
            if d > BOAT_REACH + 0.5:
                return (f"the crosshair's block {tb.x},{tb.y},{tb.z} is {d:.1f} blocks from your eyes; a boat places only within "
                        f"{BOAT_REACH:g}: nothing used. Get closer (its feet within ~3 blocks)")
    return None


async def frozen_snap(mc: Any) -> Any:
    """A read with the world frozen under the TRAINING tick freeze, resumed again at once (live 2026-10-16 run 7: a
    100-tick sprint used 304 ticks of its budget, mostly standing still for the look-ahead reads). Only the read is
    frozen: a nested skill run while the world stays frozen would find a pause it did not take."""
    fr = getattr(mc, "frozen_reads", None)
    if fr is None:
        return await mc.snap_motor()
    async with fr():
        return await mc.snap_motor()


STANDING_FRACTIONS = (0.0, 0.0625, 0.125, 0.1875, 0.25, 0.375, 0.5, 0.5625, 0.625, 0.75, 0.8125, 0.875, 0.9375)
"""Fractions of a block the feet rest at on something (full blocks, carpets and snow layers, slabs, beds, soul sand,
farmland, path, chests, enchanting tables...); feet elsewhere are in the air."""


def airborne(snap: Any) -> bool:
    """The feet read between the heights anything stands at (:data:`STANDING_FRACTIONS`): in the air, falling or mid-jump.
    Only called once a look straight down found nothing under the middle (``_under_feet``)."""
    pos = getattr(snap, "position", None)
    if pos is None:
        return False
    frac = float(pos.y) - math.floor(float(pos.y))
    return min(min(abs(frac - f), abs(frac - f - 1.0)) for f in STANDING_FRACTIONS) > 0.02


def in_lava_now(snap: Any, lava: Any = ()) -> bool:
    """Whether the player stands in lava: the HUD's lava overlay (the eyes in lava), or burning with lava located in the
    feet's own cell (``lava``: located points with x, y, z; live 2026-10-29 EC2 i1 stood in a lava flow on its stairs,
    eyes clear, the F3 look naming lava in its own cell)."""
    hud = getattr(snap, "hud", None)
    hud = hud() if callable(hud) else hud
    if bool(getattr(hud, "in_lava_overlay", False)):
        return True
    pos = getattr(snap, "position", None)
    # F3's fluid ray names lava in the player's own cells (the eyes or feet inside it): live 2026-11-11 i2, sunk in the
    # Nether's lava sea at y 26.8, the overlays read nothing, so every move out was refused "LAVA AHEAD" and the jump was
    # stopped by the burn, 13 -> 0 with the kit
    tf = getattr(snap, "targeted_fluid", None)
    if pos is not None and tf is not None:
        with contextlib.suppress(Exception):
            cell, fid = tf[0], str(tf[1])
            if "lava" in fid and abs(cell.x + 0.5 - pos.x) <= 1.0 and abs(cell.z + 0.5 - pos.z) <= 1.0 and pos.y - 1.0 <= cell.y <= pos.y + 1.7:
                return True
    if pos is None or not bool(getattr(hud, "on_fire", False)):
        return False
    fx, fz = math.floor(pos.x), math.floor(pos.z)
    return any(math.floor(q.x) == fx and math.floor(q.z) == fz and pos.y - 1.2 <= q.y <= pos.y + 1.0 for q in lava)


def in_water_now(snap: Any) -> bool:
    """Whether the player swims: the HUD's underwater overlay (the eyes in water), or F3's fluid line naming water in
    the player's own cells. A drop ahead is then a swim, not a fall: water breaks it (live 2026-11-16 i2, a 1x1 pit full
    of flowing water by its portal: every standing move and retrace stopped DROP AHEAD at the uneven floor under the
    water, 44 steps without progress)."""
    hud = getattr(snap, "hud", None)
    hud = hud() if callable(hud) else hud
    if bool(getattr(hud, "underwater", False)):
        return True
    pos = getattr(snap, "position", None)
    tf = fluid_of(snap)
    if pos is None or tf is None:
        return False
    with contextlib.suppress(Exception):
        cell, fid = tf[0], str(tf[1])
        if "water" in fid and abs(cell.x + 0.5 - pos.x) <= 1.0 and abs(cell.z + 0.5 - pos.z) <= 1.0 and pos.y - 0.5 <= cell.y <= pos.y + 1.7:
            return True
    return False


LAVA_AT = re.compile(r"LAVA AHEAD at (-?\d+),(-?\d+),(-?\d+)")


async def hurt(ctx: SkillContext, mc: Any, s: Any, hp: dict[str, Any], during: str, *, stop: bool = True) -> Outcome | None:
    """``direct.damaged`` (keys released) when health fell below the previous reading; else note the reading. With
    ``stop`` False the loss is only counted (``hp["lost"]``) and the call goes on."""
    h = s.health
    if h is None:
        return None
    ref = hp.get("ref")
    hp["ref"] = h
    if ref is not None and h < ref - 0.25:
        hud = getattr(s, "hud", None)  # a property on the motor Snapshot (live 2026-10-16 run 9: called as a method, the
        hud = hud() if callable(hud) else hud  # reflex never fired; the player walked on through fire, 20 -> 4)
        if hud is not None and (getattr(hud, "in_lava_overlay", None) or getattr(hud, "on_fire", None)) and not hp.get("lava_escaped"):
            # lava contact: back out the way you came at once, also in the pure arm (live 2026-10-16 run 5: a walk met
            # a spreading lavafall flow; the move went on and the player stood in lava until dead, 20 -> 0 in ~4 s,
            # while a decision takes 10-40 s)
            hp["lava_escaped"] = True
            await mc.release()
            with contextlib.suppress(Exception):
                await mc.set_keys(KeyState(back=True, jump=True))
                await mc.wait(LAVA_ESCAPE_TICKS)
                await mc.release()
            return Outcome.failed(ctx.call, "direct.damaged", f"health {ref:g} -> {h:g} during {during}: LAVA / FIRE contact, backed out {LAVA_ESCAPE_TICKS} ticks the way you came (still burning: get clear of fire, eat to heal)")
        if not stop:
            hp["lost"] = (hp.get("lost") or 0.0) + (ref - h)
            if hp["lost"] < RESPONSE_LOSS_LIMIT or hp.get("end_escape"):
                return None  # an escape at low health runs on (S2 v5: stopping the water pour at 7 -> 3 was death)
            # decided while already hurt (the call is the response), but still losing health: the response is not
            # working (live 2026-10-20 FortF-5: "move; use ticks=100" behind a shield, two blazes' melee from the side,
            # 16 -> 7 in one call, knocked off the platform, dead)
            await mc.release()
            return Outcome.failed(ctx.call, "direct.damaged", f"health {hp.get('start', ref):g} -> {h:g} during {during}: still losing health "
                                  f"({hp['lost']:g} in this call) although it was the response to being hurt: stopped")
        await mc.release()
        return Outcome.failed(ctx.call, "direct.damaged", f"health {ref:g} -> {h:g} during {during}")
    return None


def fluid_of(s: Any) -> tuple[Any, str] | None:
    """F3's targeted fluid on a snapshot: ``(position, id)`` or None. The motor Snapshot has it as a property; it was read
    as a method behind ``callable(...)``, which a property's value never is, so every look-ahead read no fluid at all (live
    2026-10-24: 4419 traced looks, every 'fluid' None, though F3 showed water and flowing_water: the coarse lava stop and
    the water rules never ran live; the tests' fakes had it as a lambda)."""
    v = getattr(s, "targeted_fluid", None)
    return v() if callable(v) else v


def on_water(fl: Any, lvl: int) -> bool:
    """F3's targeted fluid is water no higher than the block at the feet (``lvl`` + 1 for a boat or a walker; ``lvl`` + 2
    for a swimmer, whose feet are below the surface block): the path goes on over water, not over a drop. A fall into
    water does no damage, and a boat or a swim crosses it (live 2026-10-23 RSGW-56: rowing a boat along the coast, every
    forward stopped 'DROP AHEAD' at the sea floor below; 2026-10-24 RSGX-23: swimming at the surface, feet 61.9 under the
    y 62 surface block, the forward swim stopped at 'a submerged drop' and the pilot swam backwards to get across). Water
    more than PROBE_DROP below the feet is past a drop, not a way on (a sim walk read a pool 10 blocks down beyond a cliff
    edge as 16 blocks of path and walked off the edge onto the stone before it)."""
    return fl is not None and "water" in str(fl[1]) and lvl - PROBE_DROP <= getattr(fl[0], "y", lvl + 9) <= lvl + 2


def stopped_detail(label: str, out: Outcome, done: list[str], notes: list[str], warn: str | None) -> str:
    """The detail of a call one primitive stopped: the stop first, then the notes gathered before it (a fight's swings,
    hits and end; a profiler chart closed), which the stop used to drop (live 2026-10-23 FULL_rsg_village i2: a zombie
    fight stopped by the damage check, 12 -> 4, with no word on how the fight went; the player died sheltering after)."""
    stop = f"{label} -> {out.reason}" + (f" ({out.detail})" if out.detail else "") + (f"; done before: {', '.join(done)}" if done else "")
    seen = [n for n in notes if n and n not in (out.detail or "")]
    return "; ".join(x for x in (warn, stop[:900], *seen) if x)[:1400]


def burning_ahead(snap: Any, mc: Any, heading: float, length: float, verified: float | None = None, not_lava: Any = (), *, ahead_only: bool = False) -> str | None:
    """Fire or lava the frame shows in the walking corridor within ``length`` blocks at the feet level (one below to one
    above), as "kind at x,y,z, d blocks"; None when nothing is seen there. The F3 look-ahead cannot see fire (a fire block
    has no outline to target): live 2026-10-16 run 9 sprinted into a netherrack fire cluster, 20 -> 4, then died.
    ``verified``: the distance the look-ahead's rays found solid top faces along the path; they sample it less than a
    block apart and name lava as a fluid, so frame "lava" on the path line inside it is a false reading (live 2026-10-17
    pearls run 4: orange-tipped warped-forest plants stopped sprint after sprint as lava).
    ``ahead_only`` (an escape: the player is being hurt): only fire or lava in the walking line ahead counts, not beside
    or behind the feet (live 2026-10-22 attempt 173758: burning beside a lava breach, the moves away from it were
    refused for the lava 0.9 blocks off to the side, and the player died there)."""
    pos = snap.position
    if pos is None:
        return None
    pts: list[tuple[str, Any]] = []
    try:
        from rsg.motor.hazards import lava_evidence

        pts += [("lava", q) for q in lava_evidence(mc, snap)[0]]
    except Exception:  # noqa: BLE001 - no hazard channel: nothing seen
        pass
    with contextlib.suppress(Exception):
        pts += [(str(o.kind), o.position) for o in (snap.hazards_of(HazardKind.FIRE, HazardKind.LAVA) or []) if o.position is not None]
    if ahead_only and in_lava_now(snap, [q for kind, q in pts if "lava" in kind]):
        pts = [(kind, q) for kind, q in pts if "lava" not in kind]  # an escape from a cell that is itself lava (in_lava_now)
    best = None
    hr = math.radians(heading)
    ux, uz = -math.sin(hr), math.cos(hr)
    for kind, q in pts:
        if not (pos.y - 1.5 <= q.y <= pos.y + 1.0) or not corridor_hit(pos.x, pos.z, heading, length, q.x, q.z):
            continue
        if ahead_only and not corridor_hit(pos.x, pos.z, heading, length, q.x, q.z, half_width=0.8, behind=-0.8):
            continue
        d = math.hypot(q.x - pos.x, q.z - pos.z)
        if kind == "lava" and (math.floor(q.x), math.floor(q.y), math.floor(q.z)) in not_lava:
            continue  # an F3 look found something else there
        if kind == "lava" and verified is not None:
            along = (q.x - pos.x) * ux + (q.z - pos.z) * uz
            if abs((q.x - pos.x) * uz - (q.z - pos.z) * ux) < 0.8 and along <= verified:
                continue  # on the path line within the ground the rays verified: not lava
        if best is None or d < best[0]:
            best = (d, kind, q)
    if best is None:
        return None
    d, kind, q = best
    return f"{kind} at {q.x:.0f},{q.y:.0f},{q.z:.0f}, {d:.1f} blocks ahead"


def hazard_block(snap: Any, mc: Any, keys: tuple[str, ...], ticks: int, drop_limit: int, *, not_lava: Any = (), ahead_only: bool = False) -> tuple[str, str] | None:
    """(reason, detail) when a move of ``ticks`` with ``keys`` would enter visible lava or fire, or a known
    drop deeper than ``drop_limit``; None when the gate has nothing certain against it. Fire as the motor's walk sees it
    (:func:`rsg.motor.primitives.move.fire_in_path`; live 2026-10-24 i1: a piglin fight walked into a netherrack fire,
    19 -> 7, then the burning killed the player). ``not_lava``: block cells
    (x, y, z) an F3 look found not to be lava (frame lava readings there are skipped). ``ahead_only`` (an escape while
    being hurt): lava counts only in the walking line ahead, not beside or behind the feet (:func:`burning_ahead`)."""
    pos, fac = snap.position, snap.facing
    if pos is None or fac is None:
        return None  # nothing located: the gate never blocks on unknowns (reflexes / alarms still run)
    h = heading_of(fac.yaw, keys)
    if h is None:
        return None
    length = corridor_length(keys, ticks)
    try:
        from rsg.motor.hazards import lava_evidence

        lava, _unlocated = lava_evidence(mc, snap)
    except Exception:  # noqa: BLE001 - no hazard channel: nothing certain to block on
        lava = []
    if ahead_only and in_lava_now(snap, lava):
        lava = []  # an escape from a cell that is itself lava: the way out may run through lava (in_lava_now)
    for q in lava:
        if (math.floor(q.x), math.floor(q.y), math.floor(q.z)) in not_lava:
            continue
        if abs(q.y - pos.y) <= 2.5 and corridor_hit(pos.x, pos.z, h, length, q.x, q.z, **({"half_width": 0.8, "behind": -0.8} if ahead_only else {})):
            return "direct.lava_ahead", f"lava at {q.x:.0f},{q.y:.0f},{q.z:.0f} within {length:.1f} blocks along yaw {h:.0f}"
    try:
        from rsg.motor.primitives.move import fire_in_path, fire_points

        width = float(getattr(getattr(mc, "facts", None), "player_width", 0.6))
        fire = fire_in_path(pos, h, length, fire_points(snap), half_width=width / 2.0)
    except Exception:  # noqa: BLE001 - no hazard channel: nothing certain to block on
        fire = []
    if fire:
        q = fire[0]
        return "direct.fire_ahead", f"fire at {q.x:.0f},{q.y:.0f},{q.z:.0f} within {length:.1f} blocks along yaw {h:.0f}"
    for o in snap.hazards_of(HazardKind.DROP, HazardKind.VOID) or []:
        deep = o.kind is HazardKind.VOID or (o.depth_blocks is not None and o.depth_blocks > drop_limit)
        if not deep:
            continue
        if o.position is not None:
            hit = corridor_hit(pos.x, pos.z, h, length, o.position.x, o.position.z)
        elif o.yaw_offset_deg is not None and o.distance_est is not None:
            rel = wrap_degrees(h - fac.yaw)
            hit = abs(wrap_degrees(o.yaw_offset_deg - rel)) <= 25.0 and o.distance_est <= length
        else:
            hit = False
        if hit:
            depth = "void" if o.kind is HazardKind.VOID else f"{o.depth_blocks:.0f}-block drop"
            return "direct.drop_ahead", f"{depth} within {length:.1f} blocks along yaw {h:.0f}"
    return None


HIT_BY_MOB = ("arrow", "skeleton", "zombie", "creeper", "spider", "pillager", "piglin", "hoglin", "blaze", "ghast", "explode", "attack")
HIT_BY_LAVA = ("lava", "fire", "burn")


def hit_by_lava_heard(subtitles: Any) -> bool:
    """False when the subtitles name an arrow or a mob and nothing of lava or fire (the hit was not lava a dig let out);
    True otherwise, the blind back-out's default."""
    text = " ".join(f"{getattr(l, 'key', '') or ''} {getattr(l, 'stem', '') or ''} {getattr(l, 'text', '') or ''}".lower() for l in subtitles)
    if any(k in text for k in HIT_BY_LAVA):
        return True
    return not any(k in text for k in HIT_BY_MOB)


async def guarded(ctx: SkillContext, mc: Any, coro: Any, hp: dict[str, Any], what: str, *, back_out: bool = True) -> Outcome:
    """Run a motor delegate (a dig, a break) while watching the live view: a new hit, or lava / fire contact, cancels
    it, lets go of every key and hands back; on lava or fire it backs out the way it came first (live 2026-10-16 run
    13: a tunnel walked out of its cut into a lava flow and went on, 20 -> 3, dead). A dig started while already hurt
    (damage_stop False) stops only on lava contact. ``back_out`` False: a hit of unknown cause only stops it (no cut
    behind to back out along: a mine_at, live 2026-10-22 attempt 230246: a break went on through a zombie's hits and
    knockback, 20 -> 0)."""
    task = asyncio.ensure_future(coro)
    h0 = None
    with contextlib.suppress(Exception):
        hud0 = ctx.views.latest().hud
        h0 = getattr(hud0.value_or_none(), "health", None) if hud0.known else None
    stop_hits = bool(hp.get("damage_stop", True))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=DIG_WATCH_S)
            if task.done():
                break
            hud = None
            with contextlib.suppress(Exception):
                r = ctx.views.latest().hud
                hud = r.value_or_none() if r.known else None
            if hud is None:
                continue
            lava = bool(getattr(hud, "in_lava_overlay", False)) or (stop_hits and bool(getattr(hud, "on_fire", False)))
            h = getattr(hud, "health", None)
            hit = stop_hits and h0 is not None and h is not None and h < h0 - 0.25
            # a dig decided while already hurt is the response and runs on, but not while it keeps losing health: the
            # limit the moves use (hurt(); live 2026-10-23 FULL_rsg_village: a mine_target started at 8 HP went on while a
            # cave spider bit, 8 -> 0)
            hit = hit or (not stop_hits and h0 is not None and h is not None and h0 - h >= RESPONSE_LOSS_LIMIT)
            air = getattr(hud, "air", None)
            if air is not None and air < LOW_AIR_STOP and not lava:
                # underwater with the air running out: drowning takes 2 HP a second once it is gone, and a dig only stops
                # on a hit after that (live 2026-10-23 FULL_rsg_village: a mine_target on gravel underwater ran 26 s
                # through the low-air alarm and the drowning, 20 -> 0)
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
                await mc.release()
                return Outcome.failed(ctx.call, "direct.low_air", f"{what} stopped: air {air}/10 underwater; swim up for air now (hold jump), then finish it from above the surface or from a pocket")
            if not (lava or hit):
                continue
            # a hit whose cause the HUD cannot tell (the overlays unread: unvalidated on this client) may be lava the
            # dig just let out, so it backs out along its own cut too (live 2026-10-22 attempt 173758: the first cut
            # of a tunnel opened onto flowing lava, the hit stopped it with no plug and no retreat, and the player
            # burned to death beside the breach)
            unknown = back_out and getattr(hud, "in_lava_overlay", None) is None and getattr(hud, "on_fire", None) is None
            in_end = False
            if unknown and not lava:
                # the subtitles can tell: an arrow or a mob and no lava or fire is a hit, and backing out walks into the
                # shooter (live 2026-11-07 i2: a skeleton's arrow stopped a tunnel into a hill, the blind back-out stepped
                # back into the open, 8 -> 1)
                with contextlib.suppress(Exception):
                    sn = await mc.snap()
                    # the End has no lava (fire shows on the HUD): a hit there is the dragon, its breath cloud or a
                    # fireball, and backing down the cut stays in the cloud (live 2026-11-16 END-472, END-473: stairs up
                    # from the arrival platform, breath 20 -> 14, backed out down the stairs, dead within 30 s)
                    in_end = getattr(sn, "dimension", None) is Dimension.END
                    if in_end or not hit_by_lava_heard(getattr(sn, "subtitles", None) or ()):
                        unknown = False
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            await mc.release()
            if lava or unknown:
                with contextlib.suppress(Exception):
                    await mc.set_keys(KeyState(back=True, jump=True))
                    await mc.wait(LAVA_ESCAPE_TICKS)
                    await mc.release()
            what_hit = (f"LAVA / FIRE contact: backed out {LAVA_ESCAPE_TICKS} ticks the way you came" if lava
                        else f"hit (lava or fire could not be ruled out: backed out {LAVA_ESCAPE_TICKS} ticks the way you came)" if unknown
                        else "hit in the End: the dragon's breath cloud, a fireball or its body (no lava here). In purple, get out of it "
                             "crosswise at once (breath_check shows where it is clear)" if in_end else "hit")
            return Outcome.failed(ctx.call, "direct.damaged", f"{what} stopped: {what_hit} (health {h0 if h0 is not None else '?'} -> {h if h is not None else '?'})")
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
    return task.result()


GUI_BLOCKS = ("furnace", "smoker", "chest", "barrel", "crafting_table", "shulker_box", "hopper", "dispenser", "dropper",
              "brewing_stand", "enchanting_table", "anvil", "smithing_table", "loom", "cartography_table", "grindstone", "stonecutter")
"""Blocks whose use opens a screen (the furnace and blast furnace by 'furnace', chests and ender chests by 'chest')."""


GHAST_SOUND = "entity.ghast"
"""Subtitle key stem of every ghast sound (ambient, warn, shoot, hurt)."""


async def ghast_heard(mc: Any, last: Any = None) -> str | None:
    """The subtitle line of a ghast in the Nether ('Ghast cries (right)'), or None (none heard, not the Nether, or the
    subtitles unread: the check never blocks on a missing reading). Live 2026-10-27 EC2 i1 died three times in four hours
    knocked off bridges over the lava sea, twice by ghast fireballs; the route guide's warning alone did not stop it."""
    from rsg.core.units import Dimension

    with contextlib.suppress(Exception):
        if last is not None and getattr(last, "dimension", None) not in (Dimension.NETHER, None):
            return None  # no full capture outside the Nether
        s = await mc.snap()
        if s.dimension is not Dimension.NETHER:
            return None
        for line in s.subtitles or ():
            if line.key is not None and subtitle_stem(line.key).startswith(GHAST_SOUND):
                d = getattr(line.direction, "value", "")
                return f"{line.text} ({d})" if d and d != "none" else str(line.text)
    return None


class DirectPrims:
    spec = SkillSpec(
        name=SKILL,
        summary="1-3 exact primitives chosen by the per-step policy (look, move, attack, mine, use, hotbar, GUI clicks)",
        params_model=PrimsParams,
        default_tick_budget=200,
        max_tick_budget=2400,
        risk=RiskClass.LOW,
    )

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry
        self._clock = time.monotonic  # wall clock for subtitle ages (wait_perch); a test swaps it
        self._bridge_out: dict[tuple[int, int, int], int] = {}
        """Blocks out from land of each block a Nether bridge placed (:data:`NETHER_BRIDGE_MAX`)."""

    async def safe_idle(self, ctx: SkillContext) -> None:
        await ctx.body.release_all()

    async def run(self, ctx: SkillContext) -> Outcome:
        from rsg.motor.context import MotorAbort, MotorContext

        p = PrimsParams(**ctx.call.params)
        mc = MotorContext(ctx)
        if getattr(mc, "lockstep", None) is not None:
            self.warm_fight()  # SAM 2 for fight, loaded in the background before the first fight needs it
        done: list[str] = []
        notes: list[str] = []
        try:
            s0 = await mc.snap_motor()
            if getattr(s0, "profiler_chart", None) is True:
                # a profiler chart left open (an interrupted pie_scan) hides F3's "Targeted Entity": every fight and hit
                # would hold its swings back (live 2026-10-22 attempt 193017: 0 swings at a skeleton, then dead)
                with contextlib.suppress(Exception):
                    if await close_profiler_chart(ctx, mc) is not True:
                        notes.append("closed the F3 profiler chart left open (it hides F3's Targeted Entity line)")
            hp: dict[str, Any] = {"ref": s0.health, "notes": notes, "start": s0.health, "sneak": p.sneak_mode, "damage_stop": p.damage_stop}
            pinned = await hold_sneak(ctx, bool(p.sneak_mode))
            for a in p.actions:
                try:
                    if hp.get("sneak") and not pinned and a.do not in ("move", "sneak", "pillar", "bridge", "tunnel", "stairs", "retrace"):
                        # crouched through looks, uses and mining too, not only moves (live 2026-10-13: a look + place
                        # right after a crouched walk stood the player up and the leftover slide dropped it into lava)
                        await mc.set_keys(KeyState(sneak=True))
                    out = await self._one(ctx, mc, a, p, hp)
                    # in a call decided while hurt (the escape), a turn or a hotbar pick leading into the next action is
                    # not stopped for the loss (live 2026-11-07 END-43: "look_at; move" out of a cloud, a breath tick
                    # during the turn, 11 -> 5, stopped the call before the move: dead at the next tick). The loss counts
                    # at the next action, whose own checks decide
                    lead_in = not p.damage_stop and a.do in INSTANT_ACTIONS and a is not p.actions[-1]
                    if out is None and a.do not in TIMED and not lead_in:  # timed primitives check between chunks
                        out = await hurt(ctx, mc, await mc.snap_motor(), hp, a.do, stop=p.damage_stop and not getattr(mc, "no_safety", False))
                except MotorAbort as abort:
                    r = abort.result
                    if r.reason in ("core.cancelled", "core.aborted", "core.preempted"):
                        return Outcome.cancelled(ctx.call, r.reason, f"after {done}: {r.detail}"[:600])
                    out = Outcome.failed(ctx.call, r.reason, r.detail[:600])
                except (ValueError, RuntimeError) as exc:  # ContractViolation / WorldPausedError are RuntimeErrors
                    out = Outcome.failed(ctx.call, "direct.primitive_error", f"{a.do}: {type(exc).__name__}: {exc}"[:600])
                if out is not None:
                    detail = stopped_detail(a.label(), out, done, notes, mc.warnings_text())
                    return out.model_copy(update={"skill": ctx.call.skill, "call_id": ctx.call.call_id, "detail": detail})
                held = hp.pop("held", None)
                done.append(a.label() + (f" (held {held:.0f}t)" if held is not None else ""))
        finally:
            try:
                await mc.release()
                if hp.get("sneak") and not pinned and ctx.body.lease_active and not ctx.clock.paused:
                    await mc.set_keys(KeyState(sneak=True))  # stay crouched until the next call (the max-hold watchdog ends it)
            except Exception:  # noqa: BLE001 - a revoked lease: the keys belong to the new owner, who released them
                pass
        s = await mc.snap_motor()
        pa, pb = getattr(s0, "position", None), getattr(s, "position", None)
        if pa is not None and pb is not None and pb.y < pa.y - 1.5:
            # the call ended lower than it began: still falling? (the world freezes while the model thinks, and live
            # 2026-10-16 the model read a mid-fall position as "slid down onto a ledge", then fell 14 more blocks)
            with contextlib.suppress(Exception):
                await mc.wait(2)
                s2 = await mc.snap_motor()
                if s2.position is not None and s2.position.y < s.position.y - 0.3:
                    notes.append(f"IN THE AIR: still falling (Y {s.position.y:.1f} -> {s2.position.y:.1f} in 2 ticks); the fall goes on when the world resumes"
                                 + ("; a long fall: pearl_down (an ender pearl in the hotbar) throws one at the ground below and lands you there for 5 damage"
                                    " (not a held water bucket: a held use clicks every 4 ticks, 4-15 blocks of fall apart near the "
                                    "ground, and misses its moment: END-35 held use ticks=90 from 26 up and died)"
                                    if s.position.y - s2.position.y > 1.5 and s2.hotbar_index_of("minecraft:ender_pearl") is not None else ""))
                    s = s2
        ev = s.f3_evidence(f"ran {', '.join(done)}") or s.hud_evidence(f"ran {', '.join(done)}")
        warn = mc.warnings_text()  # MotorConfig.safety "minimal": refusals that went ahead as warnings
        if hp.get("lost"):
            notes.append(f"health {hp['start']:g} -> {s.health if s.health is not None else hp['ref']:g} during the call (already being hurt when it was decided: not stopped)")
        extra = "; ".join([x for x in (warn, *notes) if x])
        if ev is None:
            return Outcome.unverified(ctx.call, ((f"{extra}; " if extra else "") + f"ran {', '.join(done)}; no F3 / HUD reading after")[:900])
        out = Outcome.succeeded(ctx.call, [ev])
        return out.model_copy(update={"detail": extra[:900]}) if extra else out

    # -- one primitive (None: done; an Outcome: stop the call with it) ----------------------------------------------
    def _trace_look(self, want: float, s: Any) -> None:
        """RSG_PROBE_TRACE=<file>: one record per look-ahead look (benches compare them with the terrain afterwards)."""
        looks = self.__dict__.get("_probe_looks")
        if looks is None:
            return
        tb, pos, fac = s.targeted_block, s.position, s.facing
        fl = fluid_of(s)
        looks.append({"want": want, "pitch": None if fac is None else round(float(fac.pitch), 2), "yaw": None if fac is None else round(float(fac.yaw), 2),
                      "pos": None if pos is None else [round(pos.x, 3), round(pos.y, 3), round(pos.z, 3)],
                      "tb": None if tb is None else [tb.x, tb.y, tb.z], "id": getattr(s, "targeted_block_id", None),
                      "fluid": None if fl is None else str(fl[1]), "top": bool(tb is not None and top_face_hit(s, tb))})

    async def _ground_ahead(self, ctx: SkillContext, mc: Any, pitch0: float | None, yaw: float | None = None, under: bool = False) -> tuple[str | None, float | None, float | None, bool]:
        """The look-ahead, taken again from the ground when the player moved during its looks and it found a drop: each
        hit is judged from the position read with it, and reads taken while the feet move do not agree (live 2026-11-07
        END-19: a breath tick's knockback hop, y 61.0 -> 61.275, between two looks turned flat end stone into DROP AHEAD,
        and the escape stood in the cloud to its death; END-20: run_in from the air after a knockback, the same)."""
        res: tuple[str | None, float | None, float | None, bool] = (None, pitch0, None, False)
        for attempt in range(PROBE_RETRIES + 1):
            self._probe_positions: list[Any] | None = []
            try:
                res = await self._ground_ahead_traced(ctx, mc, pitch0, yaw, under)
                moved = probe_moved(self._probe_positions or [])
            finally:
                self._probe_positions = None
            if res[0] is None or not res[0].startswith(("DROP AHEAD", "DROP UNDER YOU")) or attempt == PROBE_RETRIES:
                return res
            # still moving when it looked (live 2026-11-07 END-24: frozen mid-sprint in lockstep, the client draws the camera
            # between the last two ticks' positions, so F3's target lay ~0.1-0.3 ahead of where its XYZ put the feet and a
            # top face read as a side face): come to rest, then look again
            if not (await settle(mc) or moved):
                return res
            pitch0 = res[1]
        return res

    async def _ground_ahead_traced(self, ctx: SkillContext, mc: Any, pitch0: float | None, yaw: float | None = None, under: bool = False) -> tuple[str | None, float | None, float | None, bool]:
        path = os.environ.get("RSG_PROBE_TRACE")
        if not path:
            return await self._ground_ahead_checked(ctx, mc, pitch0, yaw, under)
        self._probe_looks: list[dict[str, Any]] | None = []
        try:
            res = await self._ground_ahead_checked(ctx, mc, pitch0, yaw, under)
        finally:
            looks, self._probe_looks = self._probe_looks, None
        with contextlib.suppress(Exception), open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"stop": res[0], "seen": res[2], "step": res[3], "looks": looks}) + "\n")
        return res

    async def _ground_ahead_checked(self, ctx: SkillContext, mc: Any, pitch0: float | None, yaw: float | None = None, under: bool = False) -> tuple[str | None, float | None, float | None, bool]:
        """Check the ground along the walk block by block: looks at PROBE_PITCHES meet level ground at points < 1 block apart
        out to ~6 blocks, and each must land on a block's top face at a walkable height (top_face_hit). Returns (a reason
        to stop or None, the pitch to restore, the verified distance along the path or None). One shallow look cannot see a
        gap closer than where it meets the ground (live 2026-10-16: falls in runs 1-4 and 15; a simulated sweep of random
        gaps and drops fell in 5 of 40 with a single 15-degree look plus a near profile). ``yaw``: the way the walk goes
        when it is not the facing (a move backwards or sideways); the camera is left turned that way. ``under``: first look
        straight down (the move's first step)."""
        s = await frozen_snap(mc)
        if s.position is None or s.facing is None:
            return None, pitch0, None, False
        if pitch0 is None:
            pitch0 = float(s.facing.pitch)
        if under:
            why, s = await self._under_feet(ctx, mc, float(s.facing.yaw) if yaw is None else yaw, s)
            if why is not None:
                return why, pitch0, None, False
        near, lava, wall = await self._near_ground(ctx, mc, float(s.facing.yaw) if yaw is None else yaw, float(s.position.y), s)
        if lava is not None:
            return f"LAVA AHEAD at {lava}", pitch0, None, False
        if wall is STEP:
            return None, pitch0, max(near or 0.0, PROBE_MARGIN + 0.6), True  # onto the step, jumping
        if wall:
            return None, pitch0, max(near or 0.0, PROBE_MARGIN + 0.6), False  # walk up to it: a rise is climbed, a wall is BLOCKED
        if near is not None and near >= PROBE_MARGIN + 0.6:
            return None, pitch0, near, False
        vines = self.__dict__.get("_vines_at")
        if vines is not None:
            return (f"VINES AHEAD at {vines[0]},{vines[1]},{vines[2]}: twisting vines grow up out of holes, so the ground under "
                    "them cannot be seen. Break them (mine_at; they break at once) and look again, or go around"), pitch0, None, False
        edge = f"ground you can step onto runs about {near:.0f} block{'s' if round(near) != 1 else ''} ahead" if near else "the ground falls away right in front of you"
        return (f"DROP AHEAD: {edge}, then a gap or a drop of more than {self.__dict__.get('_probe_drop', PROBE_DROP)} blocks. Bridge across (bridge n=8-16), go "
                "down by digging a staircase (stairs dy=-N), or turn"), pitch0, None, False

    async def _under_feet(self, ctx: SkillContext, mc: Any, yaw: float, s: Any) -> tuple[str | None, Any]:
        """(why a standing move must not set off, the last read): a look straight down that meets nothing within
        PROBE_DROP of the feet means the player's middle is over a drop, held on an edge by its rim or by the crouch it
        just let go; the walk can slide off sideways where no look along the path went (live 2026-10-30 EC2 i2: crouched
        to its bridge's edge, it stood up and walked diagonally; a head-height block stopped half the motion, the body slid
        into an air cell beside the path the looks had checked, and fell 27 blocks into a pit, dead)."""
        lvl = math.floor(float(s.position.y) + 1e-6) - 1
        s = await self._probe_look(ctx, mc, yaw, PROBE_UNDER_PITCH, s)
        self._trace_look(PROBE_UNDER_PITCH, s)
        if s.facing is None or abs(s.facing.pitch - PROBE_UNDER_PITCH) > 4.0 or on_water(fluid_of(s), lvl):
            return None, s
        tb = s.targeted_block
        if tb is not None and tb.y >= lvl - getattr(self, "_probe_drop", PROBE_DROP):  # (an End escape or run-in allows more)
            return None, s
        falling = airborne(s)
        if not falling and s.position is not None:
            # held on an edge, the feet stay put for a tick; falling, they drop (a fall can pass any height, a slab's too)
            with contextlib.suppress(Exception):
                y0 = float(s.position.y)
                await mc.wait(1)
                s1 = await frozen_snap(mc)
                falling = s1.position is not None and float(s1.position.y) < y0 - 0.05
        if falling:
            # nothing under the middle and the feet in the air: falling, not held on an edge. The move is air control,
            # the only steering left (live 2026-11-11 i2 r19: dropped through an opened floor toward the Nether's lava
            # sea, a sprint-jump at a netherrack strip below was refused here after 0 ticks; into the lava, kit lost)
            return None, s
        below = "nothing within 20 blocks" if tb is None else f"the next block is {lvl - tb.y} down"
        return (f"DROP UNDER YOU: no ground under your middle ({below}): you are on an edge, held by its rim or the crouch. A "
                "standing move from here can slide off it: crouch first (sneak on=true) and move back onto solid ground, or "
                "dig stairs down"), s

    async def _probe_look(self, ctx: SkillContext, mc: Any, yaw: float, pitch: float, s: Any = None) -> Any:
        """Point the camera for a look-ahead read: a direct relative turn with the world going (a tick or two), then a
        frozen read, and one correction when it is more than 2 degrees off. The nested motor.look_to settled with the world
        going: live 2026-10-16 run 14, one 40-tick move used 337 ticks while a skeleton and a ghast shot at the player."""
        s = await self._probe_look_turned(ctx, mc, yaw, pitch, s)
        seen = self.__dict__.get("_probe_positions")
        if seen is not None and getattr(s, "position", None) is not None:
            seen.append(s.position)  # the look-ahead checks its reads were all taken from one place
        return s

    async def _probe_look_turned(self, ctx: SkillContext, mc: Any, yaw: float, pitch: float, s: Any = None) -> Any:
        if s is None:
            s = await frozen_snap(mc)
        for _ in range(3):
            fac = s.facing
            if fac is None:
                return s
            dyaw, dpitch = wrap_degrees(yaw - fac.yaw), pitch - fac.pitch
            if abs(dyaw) <= 2.0 and abs(dpitch) <= 2.0:
                return s
            await mc.ensure_running()
            # a turn sent the moment the world resumes can be dropped by the client (live 2026-10-17: probes read rays
            # at the old pitch, stopped walks on solid fortress brick as DROP AHEAD and left the camera at 70 degrees):
            # one tick to settle first, two for the frame to show the turn. In lockstep the world never runs here: the
            # mod turns the camera on its render thread and the capture waits for a frame rendered after the turn
            if getattr(mc, "lockstep", None) is None:
                await mc.wait(1)
            await ctx.body.look(float(dyaw), float(dpitch), LookMode.REL)
            if getattr(mc, "lockstep", None) is None:
                await mc.wait(2)
            s = await frozen_snap(mc)
        return s

    async def _near_ground(self, ctx: SkillContext, mc: Any, yaw: float, feet: float, s: Any = None) -> tuple[float | None, str | None, Any]:
        """How far along the path there is ground to walk onto (at most PROBE_DROP below the feet), from looks at 70, 50, 35
        and 25 degrees down (level ground meets them ~0.6, 1.4, 2.3 and 3.5 blocks out), nearest first; (distance or None,
        lava position or None, a wall or rise ahead). F3 names the block a ray hit but not its face, so a hit counts as
        ground only where the ray crosses that block's top: (eye height above the top) / tan(pitch) out. A hit elsewhere is
        a side face: the far wall of a gap or a drop (live 2026-10-16 run 15: such a hit read as safe ground, and the walk
        fell 10 blocks), or a wall or rise in front."""
        # coarse first: four looks (~0.6, 2.3, 4.1, 5.9 blocks out) that all land on top faces at the same height verify
        # the path; anything else (a side face, a step, lava, no target) runs the full profile. Live 2026-10-17 pearls run
        # 5: each look is a turn and a read with round trips while the world runs (~19 ticks), and a 60-tick sprint used
        # 700+ server ticks of look-ahead on flat forest floor
        lvl = math.floor(feet + 1e-6) - 1  # the block the feet stand on
        eye = eye_height(mc)
        self._vines_at: tuple[int, int, int] | None = None
        coarse_d: float | None = None
        for pt in PROBE_COARSE:
            s = await self._probe_look(ctx, mc, yaw, pt, s)
            self._trace_look(pt, s)
            if s.facing is None or abs(s.facing.pitch - pt) > 4.0:
                coarse_d = None
                break
            fl = fluid_of(s)
            if fl is not None and "lava" in str(fl[1]):
                # lava on the path stops the walk: the full profile below can end at a step down or a side face before its
                # own look reaches it (live 2026-10-23 RSG-9-r12: a coarse look named flowing_lava 5 blocks ahead in a dip,
                # the profile stopped at the dip's edge, the sprint went on into the lava, 20 -> 16, then dead burning)
                return None, f"{fl[0].x},{fl[0].y},{fl[0].z}", False
            if on_water(fl, lvl) and s.position is not None:
                coarse_d = math.hypot(fl[0].x + 0.5 - s.position.x, fl[0].z + 0.5 - s.position.z)
                continue
            tb = s.targeted_block
            if column_plant(getattr(s, "targeted_block_id", None)):
                coarse_d = None
                break
            on_plant = tb is not None and tb.y == lvl + 1 and ground_plant(getattr(s, "targeted_block_id", None))
            if tb is None or s.position is None or not (on_plant or (tb.y == lvl and top_face_hit(s, tb, eye))):
                coarse_d = None
                break
            coarse_d = math.hypot(tb.x + 0.5 - s.position.x, tb.z + 0.5 - s.position.z)
        if coarse_d is not None:
            return coarse_d, None, False
        near = None
        prev_drop: int | None = None
        side_wall: float | None = None  # a feet-level block's side face seen: a step if a later look lands on its top
        for pt in PROBE_PITCHES:
            s = await self._probe_look(ctx, mc, yaw, pt, s)
            self._trace_look(pt, s)
            if s.facing is None or abs(s.facing.pitch - pt) > 4.0:
                break
            fl = fluid_of(s)
            if fl is not None and "lava" in str(fl[1]):
                return near, f"{fl[0].x},{fl[0].y},{fl[0].z}", False
            if on_water(fl, lvl) and s.position is not None:
                near = max(near or 0.0, math.hypot(fl[0].x + 0.5 - s.position.x, fl[0].z + 0.5 - s.position.z))
                continue
            tb = s.targeted_block
            if tb is None or s.position is None:
                break
            d = math.hypot(tb.x + 0.5 - s.position.x, tb.z + 0.5 - s.position.z)
            if column_plant(getattr(s, "targeted_block_id", None)):
                self._vines_at = (tb.x, tb.y, tb.z)  # verified only up to them
                break
            if ground_plant(getattr(s, "targeted_block_id", None)):
                # roots, sprouts, grass, fungi: an outline the ray stops on, no collision; the ground is the block under
                # it, at any height (live 2026-10-20 RSG-6: short grass in a one-block dip read as a side face and the
                # ground "ended" 1 block ahead)
                g = tb.y - 1
                if g > lvl + 1:
                    return max(near or 0.0, d - 0.5), None, True  # on a rise of two or more: a wall in front
                if g == lvl + 1:
                    return max(near or 0.0, d + 0.5), None, STEP  # on a one-block step: a jump climbs it
                drop = lvl - g
                if drop > self.__dict__.get("_probe_drop", PROBE_DROP):
                    break
                if prev_drop is not None and drop > prev_drop:
                    near = max(near or 0.0, min(d, (near or 0.0) + self._step_past()))  # a step down: just past its edge
                    break
                near = max(near or 0.0, d)
                prev_drop = drop
                continue
            if tb.y == lvl + 1:
                if top_face_hit(s, tb, eye):
                    # a one-block step whose top the ray reached over open air: a jump climbs it (Minecraft's own
                    # auto-jump does this; live 2026-10-17 wastes runs: plain forward moves stopped at every step)
                    return max(near or 0.0, d + 0.5), None, STEP
                if side_wall is None:
                    side_wall = d
                continue  # its side face: a shallower look passes higher and shows whether its top is open
            if tb.y > lvl or side_wall is not None:
                # a block above feet height, or anything after a feet-level side face: a wall or rise in front
                return max(near or 0.0, (side_wall if side_wall is not None else d) - 0.5), None, True
            drop = lvl - tb.y
            if drop > self.__dict__.get("_probe_drop", PROBE_DROP):
                break
            if not top_face_hit(s, tb, eye):
                break  # the ray struck a side face: the ground in front ends before it
            if prev_drop is not None and drop > prev_drop:
                near = max(near or 0.0, min(d, (near or 0.0) + self._step_past()))  # a step down: just past its edge
                break
            near = max(near or 0.0, d)
            prev_drop = drop
        if side_wall is not None:
            return max(near or 0.0, side_wall - 0.5), None, True
        return near, None, False

    async def _support_cell(self, ctx: SkillContext, mc: Any, pos: Any, *, neighbours: bool = True) -> tuple[int, int] | None:
        """The (x, z) of the block the feet stand on: the one under the middle when a look straight down meets it at the
        feet, else (``neighbours``) the neighbour under the body's edge whose top a look finds at the feet; None when none
        is seen."""
        lvl = math.floor(pos.y + 1e-6) - 1
        fx, fz = math.floor(pos.x), math.floor(pos.z)
        s = await frozen_snap(mc)
        yaw = float(s.facing.yaw) if s.facing is not None else 0.0
        s = await self._probe_look(ctx, mc, yaw, 89.5, s)
        tb = s.targeted_block
        if tb is not None and (tb.x, tb.y, tb.z) == (fx, lvl, fz):
            return fx, fz
        if not neighbours:
            return None
        cands = sorted({(math.floor(pos.x + ox), math.floor(pos.z + oz)) for ox in (-0.3, 0.0, 0.3) for oz in (-0.3, 0.0, 0.3)} - {(fx, fz)},
                       key=lambda c: math.hypot(c[0] + 0.5 - pos.x, c[1] + 0.5 - pos.z))
        for cx, cz in cands:
            s = await self._aim_at(ctx, mc, (cx + 0.5, lvl + 1.0, cz + 0.5))
            tb = s.targeted_block
            if tb is not None and (tb.x, tb.y, tb.z) == (cx, lvl, cz):
                return cx, cz
        return None

    async def _edge_under(self, ctx: SkillContext, mc: Any, limit: int = PROBE_DROP) -> str | None:
        """Why standing up now would drop the player off an edge (no ground under its middle within PROBE_DROP, the
        crouch holding the feet on a rim), or None. Live 2026-10-30 EC2 i2: crouched at the end of its bridge at y 74,
        the middle past the last block, it turned the crouch off and tunnelled on: it slid off, fell 44 blocks into the
        Nether's lava sea and burned with its kit (2 rods, a pearl)."""
        s = await frozen_snap(mc)
        if getattr(s, "position", None) is None or getattr(s, "facing", None) is None:
            return None
        saved = self.__dict__.get("_probe_drop", PROBE_DROP)
        self._probe_drop = limit
        try:
            why, _ = await self._under_feet(ctx, mc, float(s.facing.yaw), s)
        finally:
            self._probe_drop = saved
        if why is None:
            return None
        return "your middle is over a drop (the crouch is what holds you on the rim): stay crouched and step back onto the block (move keys=back, crouched) first"

    def _step_past(self) -> float:
        """How far past a step down's verified top the walk may go: 1.5 (to its edge), 2.0 on an escape or a run-in, so
        a centred player steps off (live 2026-10-30 END-15: from the middle of its 1-wide watch pillar the top read 0
        out, its edge 1.5, and the walk needs 1.6: run_in could not step off)."""
        return 2.0 if self.__dict__.get("_probe_drop", PROBE_DROP) > PROBE_DROP else 1.5

    async def _pillar(self, ctx: SkillContext, mc: Any, n: int) -> Outcome | None:
        """Pillar n blocks: look straight down, then per block press jump and use together for PILLAR_PRESS_TICKS and
        let go until PILLAR_CYCLE_TICKS: the game repeats a held use every 4 ticks, so the use on the 4th tick of the
        jump (feet ~1.17 up) places the block, and letting go before the landing stops a second jump. One read at the end
        checks the feet rose n blocks. Live 2026-10-15: placing on reads of the jump missed 3 of 3 (a read takes ~0.6 s,
        longer than the 6 ticks the feet are clear of the block)."""
        s = await mc.snap_motor()
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "pillar: position or facing unknown")
        y0 = s.position.y
        if abs(s.facing.pitch - 90.0) > 1.0:
            out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(s.facing.yaw), "pitch": 90.0, "tol_deg": 0.5})
            if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                return out
        # a knockback still in the motion carries the jump off a 1-wide top and the block goes nowhere (live 2026-10-30
        # END-14: hit on its pillar, it pillared at once, slid 1.5 blocks off into the cloud and died): crouched (the edge
        # holds the feet) until the sideways motion has died out
        prev = start = s.position
        for _ in range(PILLAR_SETTLE_READS):
            await mc.set_keys(KeyState(sneak=True))
            await mc.wait(2)
            cur = (await mc.snap_motor()).position
            if cur is None or (abs(cur.x - prev.x) < 0.01 and abs(cur.z - prev.z) < 0.01):
                break
            prev = cur
        # the crouch stops the slide at a top's edge, the middle over air: a look straight down then meets the ground below
        # and the block goes there (live 2026-10-30 END-15: crouched on the edge of its 9-high pillar, it fell 9 blocks).
        # No stepping about here: in a cloud every tick costs (live 2026-11-07 END-17: crouched taps toward a guessed
        # support block took ~40 ticks in a fresh cloud and walked it 3.7 blocks, 20 -> 4): refuse at once instead
        here = (await mc.snap_motor()).position or start
        support = await self._support_cell(ctx, mc, here, neighbours=False)
        await mc.set_keys(KeyState())
        if support is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pillar: your middle is not over the block under you (on an edge, held by the crouch): "
                                  "a pillar there places nothing; step back onto the block first, or move out of danger instead")
        snap = await frozen_snap(mc)  # the look down may have moved the camera: straight down again for the jumps
        if snap.facing is not None and abs(snap.facing.pitch - 90.0) > 1.0:
            await self._probe_look(ctx, mc, float(snap.facing.yaw), 90.0, snap)
        for _ in range(n):
            await mc.set_keys(KeyState(jump=True, use=True))
            await mc.wait(PILLAR_PRESS_TICKS)
            await mc.set_keys(KeyState())
            await mc.wait(PILLAR_CYCLE_TICKS - PILLAR_PRESS_TICKS)
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
        prev_y = y = None
        for _ in range(12):  # standing: two equal reads
            s = await mc.snap_motor()
            y = s.position.y if s.position is not None else None
            if y is not None and prev_y is not None and abs(y - prev_y) < 1e-3:
                break
            prev_y = y
            await mc.wait(2)
        if y is None or y < y0 + n - 0.1:
            got = max(0, round(y - y0)) if y is not None else 0
            return Outcome.failed(ctx.call, "direct.pillar_missed", f"pillar: feet {y0:.2f} -> {y if y is None else round(y, 2)}, {got} of {n} blocks (is a block selected? a ceiling?)")
        return None

    async def _bridge(self, ctx: SkillContext, mc: Any, n: int, hp: dict[str, Any]) -> Outcome | None:
        """Bridge n blocks toward the cardinal the player faces: turn around, crouch, then per block back up until the
        crouch stops the player at the edge, aim at the edge block's side face (pitch 80 first: at the edge the crouched
        eye is ~0.3 block out over the gap), place, and check F3's targeted block moved one block out and the feet kept
        their height. Ends early, without error, when the back-up finds ground instead of an edge."""
        s = await mc.snap_motor()
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "bridge: position or facing unknown")
        travel = cardinal(s.facing.yaw)  # bridges run along an axis
        if travel is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"bridge: your yaw {s.facing.yaw:.0f} is between two of N/E/S/W; look_at bearing 0, 90, 180 or -90 first")
        r = math.radians(travel)
        ux, uz = round(-math.sin(r)), round(math.cos(r))  # unit step of the bridge (F3 yaw 0 = +Z, 90 = -X)
        face = wrap_degrees(travel + 180.0)
        y0 = s.position.y
        hp["sneak"] = True
        await hold_sneak(ctx, True)  # crouched for the whole bridge, and after it (the planner's sneak mode follows)
        along = lambda q: q.x * ux + q.z * uz  # noqa: E731 - distance along the bridge
        built = 0
        pitch = 80.0
        start0 = along(s.position)  # where the bridge started (land): the way off it under fire

        def under_fire(k: int, what: str) -> str:
            """Hit on the open bridge: say so, and the way off (live 2026-10-27 EC2 i1, twice in two hours: a ghast blast,
            then a skeleton's arrow knocked it off its bridge into the lava sea, its whole kit burnt; after the first arrow
            the bridge reported 'feet went down' and the pilot stood still on it to turn and raise its shield)."""
            here = mc_pos[0]
            back = abs((along(here) if here is not None else start0) - start0)
            return (f"bridge {k + 1}/{n}: {what} ({built} placed). UNDER FIRE ON AN OPEN BRIDGE: one more hit can knock you off. "
                    f"Get off it now, moving: walk forward at yaw {face:g} (the way you face) about {back:.0f} blocks back to where "
                    "it started; do not stand on it to turn, aim or block. Deal with the shooter from land and cover")

        mc_pos: list[Any] = [s.position]
        for k in range(n):
            heard = await ghast_heard(mc, s)
            if heard is not None:
                mc_pos[0] = (await mc.snap_motor()).position
                if built == 0:
                    return Outcome.failed(ctx.call, "direct.bridge_ghast", f"bridge refused: a ghast is heard ({heard}). Its fireballs knock players off "
                                          "open bridges into the lava (three deaths on 2026-10-27). Wait in cover (a tunnel, behind cobblestone) until "
                                          "no ghast is heard, or go another way (tunnel, or around on land)")
                return Outcome.failed(ctx.call, "direct.bridge_ghast", under_fire(k, f"a ghast is heard ({heard})"))
            out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": face, "pitch": pitch, "tol_deg": 0.5})
            if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                return out
            s = await mc.snap_motor()
            if s.position is None:
                return Outcome.failed(ctx.call, "motor.f3_unreadable", f"bridge {k + 1}/{n}: position unknown")
            start = along(s.position)
            last = start
            reach = 3.2 if k == 0 else 1.45  # the first block may start a little way in from the edge
            for _ in range(3 if k == 0 else 1):  # crouched, backing up stops at the edge: 20 ticks covers one block
                await mc.move(KeyState(back=True, sneak=True), 20)
                s = await mc.snap_motor()
                if s.position is None:
                    continue
                if s.position.y > y0 + 0.3:  # lifted: something hit the player (an arrow, a blast)
                    mc_pos[0] = s.position
                    return Outcome.failed(ctx.call, "direct.bridge_knocked", under_fire(k, f"feet {y0:.2f} -> {s.position.y:.2f} while backing up: knocked up by a hit"))
                if abs(s.position.y - y0) > 0.3:
                    return Outcome.failed(ctx.call, "direct.bridge_dropped", f"bridge {k + 1}/{n}: feet {y0:.2f} -> {s.position.y:.2f} while backing up ({built} placed)")
                now = along(s.position)
                if now - last < 0.05:
                    break
                last = now
                if now - start > reach:
                    hp["notes"].append(f"bridge: ground behind after {built} blocks, no edge to bridge from (stopped)")
                    return None
            if k % BRIDGE_BELOW_EVERY == 0:
                # at the edge the crouched eye hangs ~0.3 block out over the gap: straight down shows what is under it
                below = await self._below_bridge(ctx, mc, face, y0)
                if below is not None and any(b in below[1] for b in FORTRESS_BLOCKS):
                    bx, by, bz = below[0]
                    return Outcome.failed(ctx.call, "direct.over_fortress", f"bridge {k + 1}/{n}: below the gap is the nether fortress "
                                          f"({below[1].removeprefix('minecraft:')} at {bx},{by},{bz}, {math.floor(y0) - by} blocks down; {built} placed): "
                                          "never bridge over it (skeletons shoot you off open bridges); approach it from UNDER: tunnel "
                                          "or dig down well away from it, then tunnel in below its floor")
                out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": face, "pitch": pitch, "tol_deg": 0.5})  # back on the edge block
                if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                    return out
                s = await mc.snap_motor()
            out = await hurt(ctx, mc, s, hp, "bridge")
            if out is not None:
                mc_pos[0] = s.position
                return out.model_copy(update={"detail": f"{out.detail}; " + under_fire(k, "hurt while bridging")})
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
            under = math.floor(y0 + 1e-6) - 1
            tb = None
            for p_try in (pitch, 78.0, 82.0, 76.0, 84.0):
                if p_try != pitch:
                    out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": face, "pitch": p_try, "tol_deg": 0.5})
                    if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                        return out
                    s = await mc.snap_motor()
                tb = s.targeted_block
                # the block underfoot: its centre is ~0.8 block behind the player's centre at the edge (the block behind is ~1.8)
                if tb is not None and tb.y == under and s.position is not None and abs((tb.x + 0.5) * ux + (tb.z + 0.5) * uz - along(s.position)) < 1.2:
                    pitch = p_try
                    break
                tb = None
            if tb is None:
                return Outcome.failed(ctx.call, "direct.bridge_no_edge_target", f"bridge {k + 1}/{n}: no pitch 76-84 targets the block underfoot at the edge ({built} placed)")
            nether = s.dimension is Dimension.NETHER
            out_from_land = self._bridge_out.get((tb.x, tb.y, tb.z), 0)  # 0: standing on land
            if nether and out_from_land >= NETHER_BRIDGE_MAX:
                what = "refused" if built == 0 else f"stopped at {k + 1}/{n} ({built} placed)"
                return Outcome.failed(ctx.call, "direct.bridge_too_long", f"bridge {what}: you stand {out_from_land} blocks out from land on a Nether "
                                      f"bridge, and Nether bridges stop at {NETHER_BRIDGE_MAX}. Further out over the lava sea, one ghast fireball or "
                                      "arrow knocks you off into the lava (four deaths 2026-10-27/28, the last 23 blocks out). Walk back along the "
                                      f"bridge to land now (forward at yaw {face:g}, the way you face, if it runs straight) and cross elsewhere: a "
                                      "narrower gap, along the shore, or a tunnel through the netherrack around it")
            out = await delegate(ctx, self.registry, "motor.use_item", {"hold_ticks": 1})
            if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL, OutcomeStatus.UNVERIFIED):
                return out
            await mc.wait(2)
            s = await mc.snap_motor()
            if s.position is not None and s.position.y > y0 + 0.3:
                mc_pos[0] = s.position
                return Outcome.failed(ctx.call, "direct.bridge_knocked", under_fire(k, f"feet {y0:.2f} -> {s.position.y:.2f}: knocked up by a hit"))
            nb = s.targeted_block
            if nb is None or (nb.x, nb.y, nb.z) != (tb.x + ux, tb.y, tb.z + uz):
                edge = (tb.x + 0.5) * ux + (tb.z + 0.5) * uz + 0.5  # the face of the block underfoot toward the gap
                at = along(s.position) if s.position is not None else None
                if at is not None and at < edge:
                    # still on the block, short of its edge: something stopped the back-up and the crosshair met the top
                    # face (live 2026-10-23 RSG-9-r13: basalt at head height over the next cell; five calls said "is a
                    # block held?" with 27 netherrack in hand)
                    bx, bz = tb.x + ux, tb.z + uz
                    return Outcome.failed(ctx.call, "direct.bridge_blocked", f"bridge {k + 1}/{n}: backing up stopped {edge - at:.1f} block short of the "
                                          f"edge ({built} placed): a block at your feet or head height over the next cell ({bx},{tb.y + 1}..{tb.y + 2},{bz}, "
                                          f"bearing {travel:g}) stops you. Turn that way and mine it (or tunnel), then bridge again")
                return Outcome.failed(ctx.call, "direct.bridge_missed", f"bridge {k + 1}/{n}: the targeted block stayed {tb.x},{tb.y},{tb.z} after the place ({built} placed; is a block held?)")
            built += 1
            if nether:
                self._bridge_out[(tb.x + ux, tb.y, tb.z + uz)] = out_from_land + 1
            if s.position is not None and abs(s.position.y - y0) > 0.3:
                return Outcome.failed(ctx.call, "direct.bridge_dropped", f"bridge {k + 1}/{n}: feet {y0:.2f} -> {s.position.y:.2f} ({built} placed)")
        hp["notes"].append(f"bridge: {built} blocks placed toward yaw {travel:g}; facing back (yaw {face:g}), crouch on, standing at the edge")
        return None

    async def _below_bridge(self, ctx: SkillContext, mc: Any, yaw: float, y0: float) -> tuple[tuple[int, int, int], str] | None:
        """The first block F3 names below the bridge's level (feet - 1) looking down from the edge, as ((x, y, z), id), or
        None when every look lands at the bridge's level or above."""
        floor_y = math.floor(y0 + 1e-6) - 1
        for p in BRIDGE_BELOW_PITCHES:
            out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": yaw, "pitch": p, "tol_deg": 1.0})
            if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                return None
            s = await frozen_snap(mc)
            tb, bid = getattr(s, "targeted_block", None), getattr(s, "targeted_block_id", None)
            if tb is not None and bid and tb.y < floor_y:
                return (tb.x, tb.y, tb.z), str(bid)
        return None

    async def _attack_opening(self, mc: Any) -> Any:
        """The block a held attack is breaking, when opening it could let lava onto the player (at or above the feet
        and within reach of them: :func:`rsg.motor.primitives.blocks.lava_into_opening`), else None (a mob under the
        crosshair, a block below the feet, nothing targeted). Live 2026-10-21 RSG-9: "attack ticks=10" on the head
        block in front of a stalled tunnel let Nether lava pour onto the player; mine_target would have sealed it."""
        from rsg.motor.primitives.blocks import lava_into_opening

        s = await mc.snap_motor()
        tb, feet = getattr(s, "targeted_block", None), getattr(s, "position", None)
        if tb is None or feet is None or getattr(s, "targeted_entity", None) is not None:
            return None
        bid = str(getattr(s, "targeted_block_id", "") or "")
        if not bid or bid.endswith(":air") or not lava_into_opening(tb, [tb], feet):
            return None
        return tb

    async def _attack_opened(self, mc: Any, cell: Any, s: Any) -> str:
        """The held attack broke ``cell``: lava behind it is sealed as mine_target does, and the attack hands back."""
        from rsg.motor.primitives.blocks import seal_lava_opening

        where = f"{cell.x},{cell.y},{cell.z}"
        try:
            flowing, sealed, how = await seal_lava_opening(mc, cell, s.position, [s])
        except Exception as exc:  # noqa: BLE001 - the check must not turn a done break into a failure
            return f"attack: broke the block at {where} and stopped (the lava check behind it failed: {type(exc).__name__}); look before going on"
        if not flowing:
            return f"attack: broke the block at {where} and stopped there (no lava behind it)"
        lava = ", ".join(f"{c.x},{c.y},{c.z}" for c in flowing[:2])
        if sealed:
            return f"attack: LAVA was held back by the block at {where} (lava at {lava}): the opening was sealed again with {sealed.removeprefix('minecraft:')}; mine around it from further back"
        return f"attack: LAVA was held back by the block at {where} (lava at {lava}) and flows out toward you (no seal: {how}): move away from it now"

    async def _tunnel(self, ctx: SkillContext, mc: Any, n: int, hp: dict[str, Any]) -> Outcome | None:
        """``motor.tunnel_1x2`` n cells toward the cardinal the player faces, standing: a 1x2 cut with a lava check after
        every break (a break that lets lava out is sealed again). Live 2026-10-16 Fable run 6: walled in by netherrack, it dug by hand at ~2 blocks per decision."""
        s = await mc.snap_motor()
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "tunnel: position or facing unknown")
        travel = cardinal(s.facing.yaw)
        if travel is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"tunnel: your yaw {s.facing.yaw:.0f} is between two of N/E/S/W; look_at bearing 0, 90, 180 or -90 first")
        heading = {0.0: "south", 90.0: "west", 180.0: "north", -90.0: "east"}[travel]
        if hp.get("sneak") or bool(getattr(mc, "sneak_held", False)):
            why = await self._edge_under(ctx, mc)
            if why is not None:
                return Outcome.failed(ctx.call, "direct.primitive_error", f"tunnel refused: {why}")
            hp["sneak"] = False
            await hold_sneak(ctx, False)  # the cut is walked standing
            s = await mc.snap_motor()
        p0 = s.position
        t0 = ctx.clock.igt_ticks()
        r = math.radians(travel)
        ux, uz = round(-math.sin(r)), round(math.cos(r))
        along = lambda q: (q.x - p0.x) * ux + (q.z - p0.z) * uz  # noqa: E731
        filled = 0
        broke: list[str] = []  # pickaxes worn out during this cut
        while True:
            done = along(s.position) if s.position is not None else 0.0
            left = n - int(round(done))
            if left < 1:
                out = None
                break
            # a pickaxe, always (live 2026-10-16 run 8: after a hole fill selected dirt, the cut went on with dirt in hand:
            # 120 s IGT for 3.8 blocks, and the model gave the action up); the cheapest one (run 9 wore the iron one out);
            # with none left, the hand (bare_hand_slot)
            tool = await hand_or_pickaxe(ctx, mc, s)
            # the plain 1x2 cut: every break that lets lava out is sealed again at once (motor break_target seal_lava),
            # and it breaks 2 blocks per block walked instead of the trench's ~5 (live 2026-10-16 run 11: the trench wore
            # out three pickaxes in ~90 blocks, and the model went on digging by hand)
            # the sim-era gate.end.inside_pillar_ring is not the pilot's: from the arrival platform 100 out, around an
            # obsidian pillar, every sideways cut was refused (live 2026-10-30 END-5: ~30 decisions of hand-mining)
            out = await self._guarded(ctx, mc, delegate(ctx, self.registry, "motor.tunnel_1x2", {"heading": heading, "n": left, "allow_outside_ring": True, **({"tool": tool} if tool else {})}), hp, "tunnel")
            if out.reason == "direct.damaged":
                return out
            s = await mc.snap_motor()
            if (out.reason == "motor.item_missing" and tool and len(broke) < HAND_CUT_TRIES and s.position is not None
                    and dig_pickaxe(getattr(s, "hotbar", None)) != tool):
                broke.append(tool.removeprefix("minecraft:"))  # it broke mid-cut: go on with the next one, else by hand
                continue
            if out.status is OutcomeStatus.SUCCEEDED or out.reason != "motor.no_support" or filled >= TUNNEL_FILLS or s.position is None:
                break
            # a hole in the floor ahead (live 2026-10-16 run 7: two cuts stopped on 1-deep holes and the model gave up
            # on tunnelling): fill it from the block under it and cut on; a deeper hole fails the place and stops
            fx, fy, fz = math.floor(s.position.x) + ux, math.floor(s.position.y + 1e-6) - 1, math.floor(s.position.z) + uz
            item = next((str(getattr(getattr(r_, "stack", None), "item", "") or "") for r_ in (getattr(s, "hotbar", None) or ())
                         if str(getattr(getattr(r_, "stack", None), "item", "") or "") in FILL_BLOCKS), None)
            if item is None:
                break
            put = await delegate(ctx, self.registry, "motor.place_block", {"x": fx, "y": fy - 1, "z": fz, "face": "up", "item": item})
            if put.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                break
            filled += 1
            s = await mc.snap_motor()
        s = await mc.snap_motor()
        moved = f"{along(s.position):.0f}" if s.position is not None else "?"
        where = f" at {s.position.x:.1f} {s.position.y:.1f} {s.position.z:.1f}" if s.position is not None else ""
        fill_note = f", {filled} floor hole{'s' if filled != 1 else ''} filled" if filled else ""
        if broke:
            fill_note += f" ({' and '.join(broke)} broke; went on with {dig_pickaxe(getattr(s, 'hotbar', None)) or 'the hand'})"
        if out is None or out.status is OutcomeStatus.SUCCEEDED:
            hp["notes"].append(f"tunnel: {n} blocks {heading}{fill_note}, now{where}, standing ({int(ctx.clock.igt_ticks() - t0) / 20:.0f} s)")
            return None
        why = out.detail or out.reason
        if out.reason == "motor.no_support":
            why += " (a hole deeper than one block, or no block to fill it: look down at it)"
        elif out.reason == "motor.item_missing":
            why += (" (the pickaxe broke: the cut breaks 2 blocks per block walked, so a stone pickaxe lasts ~60 blocks of tunnel and an "
                    "iron one ~120; craft stone pickaxes at a crafting table: 3 cobblestone or blackstone across the top, 2 sticks down the middle;"
                    " tunnel again to go on by hand: netherrack ~2 s a block, stone ~7.5 s and it drops nothing)")
        return Outcome.failed(ctx.call, out.reason, f"tunnel {heading}: stopped after ~{moved} of {n} blocks{fill_note}, now{where}: {why}")

    async def _seal(self, ctx: SkillContext, mc: Any, hp: dict[str, Any]) -> Outcome | None:
        """``seal``: one cell back along the corridor, away from the way the player faces (snapped to N/E/S/W), then the
        cell it left plugged with two stone blocks (feet and head height, on that cell's own floor): an opening ahead loses
        its line of sight. shelter walls the four sides of the player's own cell and cannot fill an opening over a void,
        which has no face to place against (live 2026-10-23 RSG-9-r14: a tunnel at blaze height broke into a fortress
        crevice; shelter put its blocks into the tunnel behind the player, the way back was blocked, and blaze fire and a
        wither skeleton took 17 -> 0)."""
        from rsg.motor.context import MotorAbort
        from rsg.motor.geometry import Heading
        from rsg.motor.primitives.blocks import SEAL_BLOCKS
        from rsg.motor.primitives.move import CellState, _feet, _plug, _solid, _step_into

        s = await mc.snap_motor()
        if not any(s.hotbar_index_of(it) is not None for it in SEAL_BLOCKS):
            return Outcome.failed(ctx.call, "direct.primitive_error", "seal: no stone block in the hotbar (cobblestone, netherrack, dirt, basalt ...): put one there first")
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "seal: position or facing unknown")
        travel = cardinal(s.facing.yaw)
        if travel is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"seal: your yaw {s.facing.yaw:.0f} is between two of N/E/S/W; look_at the bearing of the opening first")
        h = Heading.from_yaw(travel)
        try:
            _s, _pos, here = await _feet(mc)
            back = h.opposite.step(here)
            if not (await _solid(mc, back.offset(0, -1, 0)) is CellState.SOLID and await _solid(mc, back) is CellState.EMPTY
                    and await _solid(mc, back.offset(0, 1, 0)) is CellState.EMPTY):
                return Outcome.failed(ctx.call, "direct.primitive_error", f"seal: the cell behind you ({back.x},{back.y},{back.z}) is not open with a floor "
                                      "(a block at feet or head height, or no floor): mine it first, or seal from where you can step back")
            await _step_into(mc, back)
            # the step ends within 0.35 of the cell's centre, but a block cannot go where the body still reaches: back off
            # until the 0.6-wide body clears the cell it left (live sim: feet 0.28 from the cell edge, the place refused)
            edge = (here.x + 0.5) * h.dx + (here.z + 0.5) * h.dz - 0.5  # the face between the two cells, along the heading
            for _ in range(4):
                pos = (await mc.snap_motor()).position
                if pos is None or pos.x * h.dx + pos.z * h.dz <= edge - SEAL_CLEAR:
                    break
                await mc.move(KeyState(forward=True, sneak=True), 2)  # the step left the player facing away from the opening
            item = await _plug(mc, here)
        except MotorAbort as abort:
            return Outcome.failed(ctx.call, abort.result.reason or "direct.primitive_error", f"seal: {abort.result.detail}")
        if item is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"seal: stepped back to {back.x},{back.y},{back.z}, but the block could not be placed into "
                                  f"{here.x},{here.y},{here.z} (look at its floor and use a block, or step back further)")
        hp["notes"].append(f"seal: stepped back to {back.x},{back.y},{back.z} and plugged {here.x},{here.y}..{here.y + 1},{here.z} with {item.removeprefix('minecraft:')}")
        return None

    async def _end_stance(self, ctx: SkillContext, mc: Any, what: str, where: tuple[int, int], rise: int, how: str, hp: dict[str, Any]) -> tuple[Any, int] | Outcome:
        """(snapshot, Y0) when the player stands in the End's fountain cell ``where`` (feet Y0 + ``rise``), stood up
        first: every aim here is solved for the standing eye; a failure saying where to stand otherwise."""
        s = await frozen_snap(mc)
        if s.position is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", f"{what}: position unknown")
        if s.dimension is not Dimension.END:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"{what} is for the End's exit fountain only")
        if (math.floor(s.position.x), math.floor(s.position.z)) != where:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"{what}: stand in the cell x {where[0]}, z {where[1]} (F3 x {where[0]}.2-{where[0]}.8, z "
                                  f"{where[1]}.2-{where[1]}.8: {how}); you are at {s.position.x:.1f} {s.position.y:.1f} {s.position.z:.1f}")
        # stand up: crouched, use on a bed places the held item instead of using the bed, and every aim is solved for the
        # standing eye. The crouch is the planner's sneak mode (hp) or a pinned key: live 2026-11-07 END-48, bed_bomb
        # crouched in the pit hit the shield's top under the S ray; END-51, bed_setup ran in the sneak mode the pilot
        # had turned on two decisions before, its second obsidian met the column bottom's south side 0.35 lower and
        # went onto bed W's foot (5,62,2), which then hid W ("no ground for bed W") and sent every bed to S
        if hp.get("sneak") or bool(getattr(mc, "sneak_held", False)):
            hp["sneak"] = False
            await hold_sneak(ctx, False)
        await mc.ensure_running()
        await mc.set_keys(KeyState())
        await mc.wait(1)
        s = await frozen_snap(mc)
        if s.position is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", f"{what}: position unknown")
        return s, math.floor(s.position.y + 1e-6) - rise

    async def _aim_at(self, ctx: SkillContext, mc: Any, point: tuple[float, float, float], s: Any = None) -> Any:
        """Turn the eye onto ``point`` (one direct turn with a frozen check, as the look-ahead does); the snapshot after."""
        if s is None:
            s = await frozen_snap(mc)
        if s.position is None:
            return s
        dx, dy, dz = point[0] - s.position.x, point[1] - (s.position.y + EYE), point[2] - s.position.z
        return await self._probe_look(ctx, mc, math.degrees(math.atan2(-dx, dz)), math.degrees(math.atan2(-dy, math.hypot(dx, dz))), s)

    async def _bed_setup(self, ctx: SkillContext, mc: Any, hp: dict[str, Any]) -> Outcome | None:
        """``bed_setup``: from the ground cell END_BUILD, the one-cycle obsidian: the two-high column END_COLUMN (bottom on
        the ground, then the top on it) and the shield END_SHIELD on the ground. The island's ground around the fountain
        differs by world (live 2026-10-30 END-8: one block lower east of the ring than north and south; END-14: two): Y0
        is read off the bedrock ring, the player stands up on cobblestone to the ring's top when the build cell is lower,
        missing supports are filled with cobblestone up to 3 deep (and so is the ground under bed W), and a cell
        holding another block is mined. Each target is checked on F3's targeted block before the click; built parts are
        kept."""
        got = await self._end_stance(ctx, mc, "bed_setup", END_BUILD, 2, "on the ground 4 east and 2 south of the pillar, next to the bed spots", hp)
        if isinstance(got, Outcome):
            return got
        s, y0 = got
        if s.hotbar_index_of("minecraft:obsidian") is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "bed_setup: no obsidian in the hotbar (it needs 3)")
        done: list[str] = []
        for py in (s.position.y - 0.5, s.position.y + 0.5, s.position.y + 1.5):  # the ring cell 3 east 1 south: bedrock,
            s2 = await self._aim_at(ctx, mc, (3.5, py, 1.5))  # its top at Y0+2 (feet height here; higher on low ground)
            tb = s2.targeted_block
            if tb is not None and (tb.x, tb.z) == (3, 1) and str(getattr(s2, "targeted_block_id", "") or "").endswith("bedrock"):
                y0 = tb.y - 1
                break
        # the build cell's ground under the ring's top (live 2026-10-30 END-14: one lower, and the column's bottom top face
        # was then above the eye, so its top block could not go on): stand up on cobblestone to the ring's height first
        self._end_y0 = y0  # pearl_in aims at the pit by it
        lift = y0 + 2 - math.floor(s.position.y + 1e-6)
        if lift > 2:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"bed_setup: the ground here is {lift} blocks under the bedrock ring's top: build up to it first")
        if lift > 0:
            slot = s.hotbar_index_of("minecraft:cobblestone")
            if slot is None:
                return Outcome.failed(ctx.call, "direct.primitive_error", f"bed_setup: the ground here is {lift} under the ring's top: it stands up on cobblestone (none in the hotbar)")
            await mc.ensure_running()
            await ctx.body.select_slot(int(slot))
            out = await self._pillar(ctx, mc, lift)
            if out is not None:
                return Outcome.failed(ctx.call, out.reason or "direct.primitive_error", f"bed_setup: standing up {lift} to the ring's height: {out.detail}"[:600])
            s = await frozen_snap(mc)
            done.append(f"stood up {lift} on cobblestone")

        def cell(rel: tuple[int, int, int]) -> tuple[int, int, int]:
            return (rel[0], y0 + rel[1], rel[2])

        def top(c: tuple[int, int, int]) -> tuple[float, float, float]:
            return (c[0] + 0.5, c[1] + 1.0, c[2] + 0.5)

        def far_top(c: tuple[int, int, int]) -> tuple[float, float, float]:
            """A point on the top face of ``c`` on its far side from the eye: a steep look down into a hole beside the
            player's own cobblestone (bed_setup stood up on it) clips that block's corner when aimed at the centre."""
            ex, ez = s.position.x - (c[0] + 0.5), s.position.z - (c[2] + 0.5)
            d = math.hypot(ex, ez)
            if d < 0.5:
                return top(c)
            return (c[0] + 0.5 - 0.3 * ex / d, c[1] + 1.0, c[2] + 0.5 - 0.3 * ez / d)

        async def block_at(target: tuple[int, int, int], point: tuple[float, float, float]) -> str | None:
            s2 = await self._aim_at(ctx, mc, point)
            tb = s2.targeted_block
            return str(getattr(s2, "targeted_block_id", "") or "") if tb is not None and (tb.x, tb.y, tb.z) == target else None

        async def place(support: tuple[int, int, int], point: tuple[float, float, float], into: tuple[int, int, int], item: str = "minecraft:obsidian") -> bool:
            s2 = await self._aim_at(ctx, mc, point)
            tb = s2.targeted_block
            if (tb is None or (tb.x, tb.y, tb.z) != support) and point == top(support):
                s2 = await self._aim_at(ctx, mc, far_top(support))
                tb = s2.targeted_block
            slot = s2.hotbar_index_of(item)
            if tb is None or (tb.x, tb.y, tb.z) != support or slot is None:
                return False
            await mc.ensure_running()
            await ctx.body.select_slot(int(slot))
            await ctx.body.use(1)
            await mc.wait(2)
            return (await block_at(into, top(into)) or "") == item

        async def fill_under(c: tuple[int, int, int], depth: int = 0) -> str | None:
            """Cobblestone into ``c`` (on the block below it) when nothing solid is seen there, the block below filled
            first when it is missing too, up to 3 deep (live 2026-10-30 END-14: the ground east of the ring two under
            it); None, or why not."""
            if (await read_cell(c) or ":air").endswith((":air", ":fire")):
                below = (c[0], c[1] - 1, c[2])
                if not await place(below, top(below), c, "minecraft:cobblestone"):
                    if depth >= 2 or await fill_under(below, depth + 1) is not None or not await place(below, top(below), c, "minecraft:cobblestone"):
                        return f"the ground at {c[0]},{c[1]},{c[2]} is missing and cobblestone could not go there on {below[0]},{below[1]},{below[2]} (cobblestone in the hotbar?)"
                done.append(f"cobblestone {c[0]},{c[1]},{c[2]}")
            return None

        async def read_cell(c: tuple[int, int, int]) -> str | None:
            """The block in ``c`` read on F3: its top face, else a side facing the eye (a built column covers its
            bottom block's top)."""
            bid = await block_at(c, top(c))
            if bid is not None:
                return bid
            eye = (s.position.x, s.position.y + EYE, s.position.z)
            for nx, nz in sorted(((1, 0), (-1, 0), (0, 1), (0, -1)), key=lambda n: -(n[0] * (eye[0] - c[0] - 0.5) + n[1] * (eye[2] - c[2] - 0.5))):
                if nx * (eye[0] - c[0] - 0.5) + nz * (eye[2] - c[2] - 0.5) <= 0.5:
                    continue  # that side faces away from the eye
                bid = await block_at(c, (c[0] + 0.5 + nx * 0.5, c[1] + 0.5, c[2] + 0.5 + nz * 0.5))
                if bid is not None:
                    return bid
            return None

        async def mine(c: tuple[int, int, int], bid: str) -> Outcome | None:
            from .direct2_skill import best_tool

            params: dict[str, Any] = {"x": c[0], "y": c[1], "z": c[2], "expect_id": bid}
            tool = best_tool(getattr(s, "hotbar", None), bid)
            if tool is not None:
                params["tool"] = tool
            out = await guarded(ctx, mc, delegate(ctx, self.registry, "motor.break_block", params), hp, "bed_setup", back_out=False)
            if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                return Outcome.failed(ctx.call, out.reason or "direct.primitive_error", f"bed_setup: could not mine {c[0]},{c[1]},{c[2]} ({bid}): {out.detail}"[:600])
            done.append(f"mined {c[0]},{c[1]},{c[2]}")
            return None

        for rel in (*END_COLUMN, END_SHIELD):
            c = cell(rel)
            under = (c[0], c[1] - 1, c[2])
            bid = await read_cell(c)
            if bid is not None and bid.endswith("obsidian"):
                continue
            if bid is not None and not bid.endswith(":air"):  # the island's ground stands higher here: mine it out
                failed = await mine(c, bid)
                if failed is not None:
                    return failed
            if rel != END_COLUMN[1]:
                why = await fill_under(under)
                if why is not None:
                    return Outcome.failed(ctx.call, "direct.primitive_error", f"bed_setup: {why}; done: {', '.join(done) or 'nothing'}")
            if not await place(under, top(under), c):
                what = "the column's bottom" if rel == END_COLUMN[1] else "the ground"
                return Outcome.failed(ctx.call, "direct.primitive_error", f"bed_setup: obsidian into {c[0]},{c[1]},{c[2]} failed: {what} at {under[0]},{under[1]},{under[2]} "
                                      f"was not in view to place on (a hole there? fill it with cobblestone first); done: {', '.join(done) or 'nothing'}")
            done.append(f"obsidian {c[0]},{c[1]},{c[2]}")
        # bed W's own cell must be clear: live 2026-11-07 END-51, an obsidian left there covered the ground's top under it,
        # which then read "missing" ("no ground for bed W"), and bed_bomb started on S, where the low-sitting dragon's
        # head broke all 7 beds as they went down
        wf = cell(END_BED_W[0])
        bid = await read_cell(wf)
        why: str | None = None
        if bid is not None and bid.endswith("obsidian"):
            why = f"obsidian stands in bed W's cell {wf[0]},{wf[1]},{wf[2]} (the kit's pickaxe cannot mine it)"
        elif bid is not None and not bid.endswith((":air", ":fire")):
            failed = await mine(wf, bid)
            if failed is not None:
                return failed
        if why is None:
            why = await fill_under(cell(END_BED_W[1]))  # bed W lies on the ground there
        if why is not None:
            done.append(f"no ground for bed W ({why}): bed_bomb starts on S")
        col, sh = cell(END_COLUMN[1]), cell(END_SHIELD)
        hp["notes"].append(f"bed_setup: ready ({', '.join(done) or 'already built'}): column up to {col[0]},{col[1]},{col[2]}, shield {sh[0]},{sh[1]},{sh[2]}; "
                           f"the stance for bed_bomb: pit cell {END_STANCE[0]},{y0 + 1},{END_STANCE[1]}")
        return None

    async def _goto_cell(self, ctx: SkillContext, mc: Any, x: int, z: int, p: Any, hp: dict[str, Any], *, limit: float = GOTO_MAX,
                         sprint: bool = False, settle: bool = True) -> Outcome | None:
        """``goto_cell x z``: onto the centre of the cell (x, z), at most ``limit`` away: standing walks toward it (each
        looked along by the move's own look-ahead, so a drop or a wall stops it), then one-tick taps, without turning,
        until within GOTO_TOL. A one-block step down (into the End fountain's pit) is walked; crouched taps could not.
        ``sprint``: the walks sprint and stop a block short (run_in's legs). ``settle=False``: a waypoint, passed within
        a block (no taps)."""
        if hp.get("sneak"):
            hp["sneak"] = False
            await hold_sneak(ctx, False)
        tx, tz = x + 0.5, z + 0.5
        for _ in range(6):  # the walks
            s = await frozen_snap(mc)
            if s.position is None or s.facing is None:
                return Outcome.failed(ctx.call, "motor.f3_unreadable", "goto_cell: position or facing unknown")
            dx, dz = tx - s.position.x, tz - s.position.z
            d = math.hypot(dx, dz)
            if d > limit:
                return Outcome.failed(ctx.call, "direct.primitive_error", f"goto_cell: {x},{z} is {d:.0f} blocks away; it walks at most {limit:.0f}: get closer first")
            if d <= (GOTO_TAP_MAX if settle else 1.0):
                break  # the last steps by taps: a look-ahead over the fountain's one-block step down reads the pillar's
                # side past it as the far wall of a drop (live 2026-10-30 END-14: stopped on the ring beside the pit)
            pitch = end_pitch(max(float(s.facing.pitch), MOVE_REST_PITCH), s.dimension)
            out = await self._one(ctx, mc, PrimAction(do="look_abs", yaw=math.degrees(math.atan2(-dx, dz)), pitch=pitch), p, hp)
            if out is not None:
                return out
            run = sprint and d > 2.0
            keys = ("forward", "sprint") if run else ("forward",)
            ticks = int((d - 1.0) / 0.28) if run else int((d - 0.3) / 0.215)
            out = await self._one(ctx, mc, PrimAction(do="move", keys=keys, ticks=max(1, min(60, ticks))), p, hp)
            if out is not None:
                return out
            s2 = await frozen_snap(mc)
            if s2.position is not None and math.hypot(tx - s2.position.x, tz - s2.position.z) > d - 0.2:
                return Outcome.failed(ctx.call, "direct.primitive_error", f"goto_cell: no progress toward {x},{z} (a drop, a wall or a hole on the way: see the notes); now at {s2.position.x:.1f} {s2.position.y:.1f} {s2.position.z:.1f}")
        if not settle:
            s = await frozen_snap(mc)
            if s.position is None or math.hypot(tx - s.position.x, tz - s.position.z) > 1.5:
                where = "unknown" if s.position is None else f"{s.position.x:.1f} {s.position.y:.1f} {s.position.z:.1f}"
                return Outcome.failed(ctx.call, "direct.primitive_error", f"goto_cell: did not reach {x},{z} (now at {where})")
            return None
        why = await self._cell_floor(ctx, mc, x, z)
        if why is not None:
            return Outcome.failed(ctx.call, "direct.primitive_error", why)
        for _pass in range(2):
            for _ in range(20):  # the taps: one tick toward the centre along the facing and its sides, no turning
                s = await frozen_snap(mc)
                if s.position is None or s.facing is None:
                    break
                ox, oz = tx - s.position.x, tz - s.position.z
                if max(abs(ox), abs(oz)) <= GOTO_TOL:
                    break
                yr = math.radians(float(s.facing.yaw))
                fwd = ox * -math.sin(yr) + oz * math.cos(yr)
                rgt = ox * -math.cos(yr) + oz * -math.sin(yr)
                keys = {k: True for k, on in (("forward", fwd > 0.12), ("back", fwd < -0.12), ("right", rgt > 0.12), ("left", rgt < -0.12)) if on}
                if not keys:
                    break
                await mc.ensure_running()
                await mc.set_keys(KeyState(**keys))
                await mc.wait(1)
                await mc.set_keys(KeyState())
                await mc.wait(3)
            await land(mc)  # a drop into a lower cell lands
            s = await frozen_snap(mc)
            if s.position is not None and max(abs(tx - s.position.x), abs(tz - s.position.z)) <= GOTO_TOL + 0.07:
                break
            # off-centre after the landing (live 2026-11-08 END-58: off the rim into the pit, landed at 1.19 and "not
            # settled", a drift after the drop or the landing dragon's wings beside it): tap again from the ground
        if s.position is None or (math.floor(s.position.x), math.floor(s.position.z)) != (x, z) or max(abs(tx - s.position.x), abs(tz - s.position.z)) > GOTO_TOL + 0.07:
            where = "unknown" if s.position is None else f"{s.position.x:.2f} {s.position.y:.1f} {s.position.z:.2f}"
            return Outcome.failed(ctx.call, "direct.primitive_error", f"goto_cell: not settled in the cell {x},{z} (now at {where})")
        hp["notes"].append(f"goto_cell: in the cell {x},{z} at {s.position.x:.2f} {s.position.y:.1f} {s.position.z:.2f}")
        return None

    async def _cell_floor(self, ctx: SkillContext, mc: Any, x: int, z: int) -> str | None:
        """Before goto_cell's taps (which walk with no look-ahead): one look at the floor under the target cell. The reason
        to refuse when the ray meets nothing there within PROBE_DROP below the feet (live 2026-11-07 END-33: beside its
        three-block bridge from the platform, goto_cell 84 17 tapped into a cell with no floor past the bridge's end: a
        23-block fall, then the void); None when the floor is there, the cell is the player's own, or nothing could be read."""
        s = await frozen_snap(mc)
        if s.position is None or s.facing is None:
            return None
        if (math.floor(s.position.x), math.floor(s.position.z)) == (x, z):
            return None
        feet = float(s.position.y)
        lvl = math.floor(feet + 1e-6) - 1
        dx, dy, dz = x + 0.5 - s.position.x, (lvl + 0.5) - (feet + EYE), z + 0.5 - s.position.z
        yaw, pitch = math.degrees(math.atan2(-dx, dz)), math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
        s1 = await self._probe_look(ctx, mc, yaw, min(89.0, pitch))
        if s1.facing is None or abs(float(s1.facing.pitch) - min(89.0, pitch)) > 4.0:
            return None
        tb = s1.targeted_block
        if tb is not None and tb.y >= lvl - PROBE_DROP and math.hypot(tb.x + 0.5 - (x + 0.5), tb.z + 0.5 - (z + 0.5)) <= 1.5:
            return None
        seen = "nothing within reach" if tb is None else f"the nearest block {lvl - tb.y} below your floor at {tb.x},{tb.y},{tb.z}"
        return (f"goto_cell: NO FLOOR in the cell {x},{z} ({seen}): it is past an edge; stepping there falls. Pick a cell "
                "with ground (or bridge to it)")

    async def _pearl_in(self, ctx: SkillContext, mc: Any, p: Any, hp: dict[str, Any]) -> Outcome | None:
        """``pearl_in``: throw an ender pearl to land in the fountain's pit (the bed_bomb stance), a steep lob that comes down
        past the perched dragon's head (the user 2026-11-06: "pearl in when you see dragon perching"). The aim is solved for
        vanilla 1.16.1 pearl flight (pearl_aim) from the eye to the pit floor at Y0 (read by bed_setup, else END_Y0_GUESS);
        the pearl teleports the feet where it lands (5 damage), then goto_cell 2 0 settles in the stance. The flight is
        waited out (~2-3 s), so the call returns with the player in the bowl."""
        s = await frozen_snap(mc)
        if s.dimension is not Dimension.END or s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pearl_in is for the End only, with the position read")
        slot = s.hotbar_index_of("minecraft:ender_pearl")
        if slot is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pearl_in: no ender pearl in the hotbar")
        y0 = int(self.__dict__.get("_end_y0") or END_Y0_GUESS)
        tx, ty, tz = PEARL_TARGET[0], y0 + PEARL_TARGET[1], PEARL_TARGET[2]
        eye = s.position.y + EYE
        aim = pearl_aim(s.position.x, eye, s.position.z, tx, ty, tz)
        if aim is None:
            d = math.hypot(tx - s.position.x, tz - s.position.z)
            return Outcome.failed(ctx.call, "direct.primitive_error", f"pearl_in: no lob lands in the pit from here ({d:.0f} blocks out): come within ~35 blocks")
        yaw, pitch, miss, flight = aim
        await mc.ensure_running()
        await ctx.body.select_slot(int(slot))
        s2 = await self._probe_look(ctx, mc, yaw, pitch)
        if s2.facing is None or abs(wrap_degrees(s2.facing.yaw - yaw)) > 1.0 or abs(s2.facing.pitch - pitch) > 1.0:
            s2 = await self._probe_look(ctx, mc, yaw, pitch, s2)
        start = s2.position
        # through motor.throw: use refuses pearls, and the End's void gate refuses them unless allow_end (live 2026-11-07
        # END-16: both refused the pilot's pearl)
        out = await delegate(ctx, self.registry, "motor.throw", {"item": "minecraft:ender_pearl", "allow_end": True})
        if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL, OutcomeStatus.UNVERIFIED):
            return out
        await mc.wait(int(flight) + 6)  # the flight, then the teleport
        s3 = await frozen_snap(mc)
        if s3.position is None or start is None or math.hypot(s3.position.x - start.x, s3.position.z - start.z) < 3.0:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"pearl_in: the pearl did not take you (still at {s3.position.x:.1f} {s3.position.y:.1f} {s3.position.z:.1f}; "
                                  "it may have hit the dragon or a block on the way): run_in instead")
        hp["notes"].append(f"pearl_in: thrown at yaw {yaw:.1f} pitch {pitch:.1f} (aimed {miss:.2f} from the pit, {flight:.0f} ticks of flight); "
                           f"landed at {s3.position.x:.1f} {s3.position.y:.1f} {s3.position.z:.1f}")
        if math.hypot(s3.position.x - 0.5, s3.position.z - 0.5) < 3.2:  # in the bowl: onto the stance
            return await self._goto_cell(ctx, mc, END_STANCE[0], END_STANCE[1], p, hp)
        return None

    async def _pearl_down(self, ctx: SkillContext, mc: Any, hp: dict[str, Any]) -> Outcome | None:
        """``pearl_down``: the fall clutch: an ender pearl thrown straight down at the ground under a falling player. The
        pearl leaves with the player's own fall speed plus 1.5 a tick, so it lands first; its teleport ends the fall
        (fall distance reset) for 5 damage. Needs ground below in F3's reach (never over the void). Live 2026-11-07
        END-16: the dragon's wings flung the pilot to y 88, 24 over the island; its pearl was refused twice (use, and the
        End's void gate) and the fall killed it."""
        s = await frozen_snap(mc)
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "pearl_down: position or facing unknown")
        if s.hotbar_index_of("minecraft:ender_pearl") is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pearl_down: no ender pearl in the hotbar")
        s2 = await self._probe_look(ctx, mc, float(s.facing.yaw), 90.0, s)
        tb = s2.targeted_block
        # F3 reaches 20 blocks: from higher, fall on a tick at a time until the ground comes into reach, then throw at once
        # (at the terminal 3.9 a tick that leaves ~5 ticks; the pearl inherits the fall speed and lands first). Live
        # 2026-11-10, three End deaths: launched 55-65 up by the dragon's wings, the old 24-tick wait (2-tick steps) gave
        # up while the player was still rising, and the pilot's next wait + pearl_down came too late
        for _ in range(PEARL_DOWN_WAIT_TICKS):
            if tb is not None or s2.position is None or getattr(s2, "on_ground", False):
                break
            await mc.ensure_running()
            await mc.wait(1)
            s2 = await frozen_snap(mc)
            tb = s2.targeted_block
        if tb is None or s2.position is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "pearl_down: no ground came into reach straight down (the void?): not thrown")
        drop = s2.position.y - (tb.y + 1)
        if drop < 4.0:
            hp["notes"].append(f"pearl_down: the ground is {drop:.1f} below: no need (a fall under 4 does not hurt)")
            return None
        out = await delegate(ctx, self.registry, "motor.throw", {"item": "minecraft:ender_pearl", "allow_end": True})
        if out.status not in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL, OutcomeStatus.UNVERIFIED):
            return out
        y_from = s2.position.y
        for _ in range(20):  # the pearl's flight: it lands within a second from 20 blocks up
            await mc.wait(2)
            s3 = await frozen_snap(mc)
            if s3.position is not None and (getattr(s3, "on_ground", False) or s3.position.y <= tb.y + 1.05):
                break
        s3 = await frozen_snap(mc)
        where = "?" if s3.position is None else f"{s3.position.x:.1f} {s3.position.y:.1f} {s3.position.z:.1f}"
        hp["notes"].append(f"pearl_down: thrown straight down from y {y_from:.1f} at {tb.x},{tb.y},{tb.z} ({drop:.0f} down); now at {where}")
        return None

    async def _run_in(self, ctx: SkillContext, mc: Any, p: Any, hp: dict[str, Any], to: tuple[int, int] | None = None) -> Outcome | None:
        """``run_in``: from the east watch spot (or anywhere east or north of the pillar within RUN_IN_MAX) into the pit
        stance by END_LANE, sprinting the long legs, the legs already behind skipped; crouched in the pit at the end (the
        goal: be in the pit before it sits, crouched). The lane keeps north of the bed blasts' craters and walks the
        bedrock (ring and bowl), which never craters (live 2026-10-30 END-13: from the cratered east the old way in
        stopped at the rim, and the pilot backed off from a perch)."""
        s = await frozen_snap(mc)
        if s.dimension is not Dimension.END or s.position is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "run_in is for the End only, with the position read")
        x, z = s.position.x, s.position.z
        tail: list[tuple[int, int]] = []
        settle_at: set[tuple[int, int]] = set()
        if to is not None and tuple(to) != END_STANCE:
            # the landing strike's cell (1,2) lies behind its wall (1,1): from the stance south along x 2.5 onto the rim
            # cell (2,2), centred there, then straight west down into it. Live 2026-11-08 END-58: the old way, (2,1)
            # then diagonally to (1,2), caught on the wall's corner at (2,2) and stuck at 2.3,1.7 while the dragon landed
            tail = [LAND_RIM, tuple(to)] if tuple(to) == LAND_STANCE else [tuple(to)]
            settle_at = {LAND_RIM} if tuple(to) == LAND_STANCE else set()
        if math.hypot(x - 0.5, z - 0.5) < 3.0:
            legs = [END_STANCE]  # inside the ring already
        elif z <= -4.0 and x <= 7.0:
            legs = list(END_LANE[1:])  # north of the craters already
        elif x >= 5.0:
            legs = list(END_LANE)
        else:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"run_in comes in from the east or the north of the pillar (now at {x:.1f} {z:.1f}): go round to the east first")
        # moved as an End escape (live 2026-10-30 END-15: waiting on its 4-high watch pillar, the first step off it was a
        # 4-block drop and run_in refused it as a calm move during a perch): drops up to END_ESCAPE_DROP, hits do not stop it
        hp["run_in"] = True
        climbs = 0

        async def leg(cx: int, cz: int, limit: float, sprint: bool, settle: bool) -> Outcome | None:
            """goto_cell onto a leg, climbing out of a dip on the way when it makes no progress there (live 2026-11-08
            END-52: the perched dragon's charge knocked the run 7 blocks off its lane into a two-deep dip at 9,60,-13;
            both the leg and the straight way to the pit then made no progress, and the perch passed)."""
            nonlocal climbs
            out = await self._goto_cell(ctx, mc, cx, cz, p, hp, limit=limit, sprint=sprint, settle=settle)
            while out is not None and out.reason == "direct.primitive_error" and "no progress" in (out.detail or "") and climbs < RUN_IN_CLIMBS:
                note = await self._climb_out(ctx, mc, cx + 0.5, cz + 0.5)
                if note is None:
                    break
                climbs += 1
                hp["notes"].append(note)
                out = await self._goto_cell(ctx, mc, cx, cz, p, hp, limit=limit, sprint=sprint, settle=settle)
            return out

        legs += tail  # the stance is then a waypoint, passed within a block
        try:
            for i, (cx, cz) in enumerate(legs):
                last = i == len(legs) - 1
                out = await leg(cx, cz, RUN_IN_MAX if i == 0 else GOTO_MAX, not last and (cx, cz) not in settle_at, last or (cx, cz) in settle_at)
                if out is not None and not last and out.reason == "direct.primitive_error":
                    # a lane leg that made no progress: straight to the stance from here instead (live 2026-11-07: the
                    # leg to 1,-5 stalled three times, END-46 twice and END-48, on fountains whose ground rises round
                    # the ring; the perch passed with the pilot outside the pit)
                    fb = await leg(END_STANCE[0], END_STANCE[1], GOTO_MAX, False, True)
                    if fb is None:
                        hp["notes"].append(f"run_in: the leg to {cx},{cz} made no progress; went straight to the pit instead")
                        break
                    out = fb
                if out is not None:
                    hp["notes"].append(f"run_in: stopped on the leg to {cx},{cz}")
                    return out
        finally:
            hp["run_in"] = False
        hp["sneak"] = True
        await hold_sneak(ctx, True)
        hp["notes"].append("run_in: in the pit, crouched")
        return None

    async def _end_route(self, ctx: SkillContext, mc: Any, p: Any, hp: dict[str, Any], to: tuple[int, int] = END_ROUTE_TO) -> Outcome | None:
        """``end_route [x z]``: across the End island toward the fountain in one call (the user 2026-11-15: "it deadass has
        to essentially traverse straight from where it spawns"; live 11-12: 38 actions and ~12 minutes from the platform
        to the ring, a fireball at 7 health on the way). Square legs, since bridges run along N/E/S/W: off the z 0 line
        first (an obsidian tower always stands on it ~42 east of the pillar) to z END_ROUTE_Z, then west along it to
        (x, z), by default END_ROUTE_TO (~25 out: the pilot looks at the fountain before going in with run_in).

        Each leg goes in chunks of END_ROUTE_CHUNK: goto_cell sprinting (the move's own look-ahead stops at drops and
        walls). A drop or a gap ahead: bridge (cobblestone) at the current height along the leg. A wall or a rise:
        _climb_out (one pillar step), else stairs up 4 along the leg. Anything else (a hit, a shot, breath, no F3) ends
        the call at once with that outcome: the pilot answers it and calls end_route again."""
        s = await frozen_snap(mc)
        if s.dimension is not Dimension.END or s.position is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "end_route is for the End only, with the position read")
        tx, tz = to
        legs: list[tuple[str, int, int]] = []
        x, z = s.position.x, s.position.z
        if x > 40.0 and abs(z - tz) > 2.0 and abs(z) < 10.0:
            legs.append(("z", math.floor(x), tz))  # off the tower's line first, along the leg's own axis
        legs.append(("x", tx, tz))
        if abs(z - tz) > 2.0 and not (x > 40.0 and abs(z) < 10.0):
            legs.insert(0, ("z", math.floor(x), tz))
        steps = bridged = climbed = 0
        start = (round(x), round(z))
        notes0 = len(hp.get("notes") or [])

        def leg_yaw(axis: str, here: Any, gx: int, gz: int) -> float:
            if axis == "x":
                return 90.0 if gx + 0.5 < here.x else -90.0
            return 0.0 if gz + 0.5 > here.z else 180.0

        async def face(yaw: float) -> Outcome | None:
            s1 = await frozen_snap(mc)
            pitch = end_pitch(max(float(s1.facing.pitch) if s1.facing is not None else 0.0, MOVE_REST_PITCH), s1.dimension)
            return await self._one(ctx, mc, PrimAction(do="look_abs", yaw=yaw, pitch=pitch), p, hp)

        for axis, gx, gz in legs:
            while steps < END_ROUTE_STEPS:
                s = await frozen_snap(mc)
                if s.position is None:
                    return Outcome.failed(ctx.call, "motor.f3_unreadable", "end_route: position unknown")
                here = s.position
                left = (gx + 0.5 - here.x) if axis == "x" else (gz + 0.5 - here.z)
                if abs(left) <= 1.0:
                    break
                step = max(-END_ROUTE_CHUNK, min(END_ROUTE_CHUNK, left))
                cx = math.floor(here.x + step) if axis == "x" else math.floor(here.x)
                cz = math.floor(here.z + step) if axis == "z" else math.floor(here.z)
                if axis == "x":
                    cz = gz if abs(here.z - (gz + 0.5)) <= 1.5 else math.floor(here.z)
                steps += 1
                n_before = len(hp.get("notes") or [])
                out = await self._goto_cell(ctx, mc, cx, cz, p, hp, limit=END_ROUTE_CHUNK + 3.0, sprint=True, settle=False)
                if out is None:
                    continue
                said = " ".join(str(t) for t in (hp.get("notes") or [])[n_before:]) + " " + (out.detail or "")
                if out.reason != "direct.primitive_error" or not ("no progress" in said or "did not reach" in said):
                    hp["notes"].append(f"end_route: stopped after {steps} steps ({bridged} bridged, {climbed} climbs), at {here.x:.0f} {here.y:.0f} {here.z:.0f}")
                    return out
                yaw = leg_yaw(axis, here, gx, gz)
                if "DROP AHEAD" in said:
                    s2 = await frozen_snap(mc)
                    idx = s2.hotbar_index_of("minecraft:cobblestone")
                    if idx is None:
                        return Outcome.failed(ctx.call, "direct.primitive_error", "end_route: a gap ahead to bridge and no cobblestone in the hotbar: put a stack there")
                    await mc.ensure_running()
                    await ctx.body.select_slot(idx)
                    await mc.wait(1)
                    out = await face(yaw)
                    if out is None:
                        n = int(min(END_ROUTE_CHUNK, max(2, abs(left))))
                        b0 = await frozen_snap(mc)
                        out = await self._bridge(ctx, mc, n, hp)
                        b1 = await frozen_snap(mc)
                        gone = 0.0
                        if b0.position is not None and b1.position is not None:
                            gone = abs((b1.position.x - b0.position.x) if axis == "x" else (b1.position.z - b0.position.z))
                        if out is not None and out.reason == "direct.bridge_blocked" and gone >= 1.0 and b1.position is not None and abs(b1.position.y - b0.position.y) < 0.5:
                            # the far side's ground stopped the back-up: the gap is crossed (the sim, 2026-11-15)
                            hp["notes"].append(f"end_route: bridged {gone:.0f} blocks to ground")
                            out = None
                    if out is not None:
                        hp["notes"].append(f"end_route: the bridge stopped after {steps} steps")
                        return out
                    bridged += 1
                    hp["sneak"] = False
                    await hold_sneak(ctx, False)
                    continue
                note = await self._climb_out(ctx, mc, (gx + 0.5) if axis == "x" else here.x, (gz + 0.5) if axis == "z" else here.z)
                if note is not None:
                    climbed += 1
                    hp["notes"].append(note)
                    continue
                out = await face(yaw)
                if out is None:
                    out = await self._stairs(ctx, mc, 4, hp)
                if out is not None:
                    hp["notes"].append(f"end_route: stairs up stopped after {steps} steps")
                    return out
                climbed += 1
            else:
                s = await frozen_snap(mc)
                where = "?" if s.position is None else f"{s.position.x:.0f} {s.position.y:.0f} {s.position.z:.0f}"
                return Outcome.failed(ctx.call, "direct.primitive_error", f"end_route: {END_ROUTE_STEPS} steps used ({bridged} bridged, {climbed} climbs), now at {where}: call end_route again")
        s = await frozen_snap(mc)
        where = "?" if s.position is None else f"{s.position.x:.1f} {s.position.y:.1f} {s.position.z:.1f}"
        d = math.hypot(s.position.x - 0.5, s.position.z - 0.5) if s.position is not None else 0.0
        del hp["notes"][notes0:]  # the legs' own stop notes were handled here
        hp["notes"].append(f"end_route: from {start[0]},{start[1]} to {where} ({d:.0f} from the pillar) in {steps} steps, {bridged} bridges, {climbed} climbs. "
                           "Look at the fountain before going in (run_in x=1 z=2 from the east)")
        return None

    async def _climb_out(self, ctx: SkillContext, mc: Any, tx: float, tz: float) -> str | None:
        """In a dip on the way to (tx, tz): when the next cell that way is solid at head height (feet + 1), the ground
        there stands two or more above the feet, more than a move's jump: pillar one block with a stone-like block from
        the hotbar and say so. None (nothing done) away from the End, within RUN_IN_CLIMB_MIN_R of the pillar, with no
        rise there, or with no block to stand on."""
        await land(mc)  # the walk that stalled jumped at the wall: read from the dip's floor, not mid-jump (one block high)
        s = await frozen_snap(mc)
        if s.position is None or s.dimension is not Dimension.END or math.hypot(s.position.x - 0.5, s.position.z - 0.5) < RUN_IN_CLIMB_MIN_R:
            return None
        dx, dz = tx - s.position.x, tz - s.position.z
        d = math.hypot(dx, dz)
        if d < 1.0:
            return None
        here = (math.floor(s.position.x), math.floor(s.position.z))
        cells: list[tuple[int, int]] = []
        for k in (0.7, 1.2, 1.7, 2.2):  # the cells along the way, the dip's own first: its wall is the first one solid head-high
            c = (math.floor(s.position.x + dx / d * k), math.floor(s.position.z + dz / d * k))
            if c != here and c not in cells:
                cells.append(c)
        hy = math.floor(s.position.y + 1e-6) + 1
        head, bid, s2 = None, "", s
        for c in cells:
            s2 = await self._aim_at(ctx, mc, (c[0] + 0.5, hy + 0.5, c[1] + 0.5))
            tb, bid = s2.targeted_block, str(getattr(s2, "targeted_block_id", "") or "")
            if tb is not None and tb.y == hy and math.hypot(tb.x + 0.5 - s.position.x, tb.z + 0.5 - s.position.z) <= 2.3 and not bid.endswith((":air", ":fire", "_bed")):
                head = (tb.x, tb.y, tb.z)
                break
            if tb is not None and (tb.x, tb.y, tb.z) == (c[0], hy, c[1]):
                break  # that cell is open head-high (seen up to it): no rise this way
        if head is None:
            return None
        hb = list(getattr(s2, "hotbar", None) or ())
        slot = next((i for i, r in enumerate(hb) if str(getattr(getattr(r, "stack", None), "item", "") or "") in CLIMB_BLOCKS), None)
        if slot is None:
            return None
        await mc.ensure_running()
        await ctx.body.select_slot(int(slot))
        out = await self._pillar(ctx, mc, 1)
        if out is not None:
            return None
        return (f"run_in: in a dip at {s.position.x:.1f} {s.position.y:.1f} {s.position.z:.1f}, the ground toward the lane two or more above the feet "
                f"({bid} head-high at {head[0]},{head[1]},{head[2]}): pillared one block to climb out")

    async def _wait_perch(self, ctx: SkillContext, mc: Any, ticks: int, hp: dict[str, Any]) -> Outcome | None:
        """``wait_perch ticks``: let the world run in WAIT_PERCH_CHUNK-tick steps, reading the subtitles and health after
        each, until the dragon is sitting on the fountain, a fireball is shot, the player is hurt, or the ticks run out
        (the user 2026-10-30: be ready for the perch by observation). Sitting is heard, not guessed from one sound (a
        flying dragon growls every 10-20 s and flaps every 30-55 ticks; live END-8 came back "PERCHED" 38 blocks out on
        one growl): its wingbeat replayed at PERCH_POLLS polls in a row (vanilla: sitting, its wings run 0.1 a tick, so
        "Dragon flaps" every 10 ticks, heard well beyond the 20 blocks it roars at; END-11 missed two perches from 30+ out
        for want of it), or its roar replayed so (SittingAttackingPhase plays the growl every tick for 40 ticks at a
        player within 20 blocks). Replayed: the subtitle is younger than it would be had it not sounded again since the
        last poll (its age is read off the fading text; wall time between polls is uneven in lockstep)."""
        s0 = await frozen_snap(mc)
        if s0.dimension is not Dimension.END:
            return Outcome.failed(ctx.call, "direct.primitive_error", "wait_perch is for the End only")
        h0, waited, why = s0.health, 0, None
        heard: list[str] = []
        last: dict[str, tuple[float, float | None]] = {}  # sound -> (monotonic time, subtitle age) at the last poll
        runs = {DRAGON_FLAP: 0, DRAGON_GROWL: 0}
        seen_growl = 0  # polls in a row with a growl of unread age
        flaps: list[int] = []  # the game ticks of the latest new wingbeats (the landing's rhythm)
        flap_trace: list[str] = []  # the wingbeat subtitle's age at each poll ("-" absent, "?" unread): why a sit was missed
        # the runs go on across back-to-back calls (no game tick between them): a sit lasts ~100 ticks and calls of
        # 20-60 ticks each started from zero, so PERCH_POLLS in a row was never reached (live 2026-11-07 END-44: the
        # dragon sat 9 times in 80 minutes and wait_perch heard none of them)
        with contextlib.suppress(Exception):
            kept = self.__dict__.get("_perch_runs")
            if kept is not None and kept[0] == ctx.clock.igt_ticks():
                last, runs, seen_growl = dict(kept[1]), dict(kept[2]), int(kept[3])
                flaps = list(kept[4]) if len(kept) > 4 else []

        def replayed(sound: str, age: float | None, now: float) -> bool | None:
            prev = last.get(sound)
            if age is None:
                return None
            if prev is None or prev[1] is None:
                return age <= 0.35
            return age + 0.05 < prev[1] + (now - prev[0])

        while waited < ticks:
            await mc.ensure_running()
            await mc.wait(WAIT_PERCH_CHUNK)
            waited += WAIT_PERCH_CHUNK
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
            s = await mc.snap()
            now = self._clock()
            found: dict[str, tuple[str, float | None]] = {}
            for line in heard_lines(s):
                key = subtitle_stem(line.key) if line.key is not None else ""
                d = getattr(line.direction, "value", "")
                text = f"{line.text}" + (f" ({d})" if d and d != "none" else "")
                if key.startswith(DRAGON_SHOOT):
                    why = f"FIREBALL: '{text}': sprint 8+ blocks sideways now, out of where it lands (the dodge may step down up to {END_ESCAPE_DROP} blocks)"
                    with contextlib.suppress(Exception):
                        self._fireball_tick = ctx.clock.igt_ticks()
                age = getattr(line, "age_s", None)
                stem = subtitle_stem(line.stem) if getattr(line, "stem", None) else ""
                if (key.startswith(FIREBALL_BURST) or stem.startswith(FIREBALL_BURST)) and (age is None or age <= 1.0) and why is None:
                    # live 2026-10-30 END-14: shot after shot burst at the pilot's feet on its pillar (15 -> 10): the cloud
                    # starts hurting a second after the burst. Sprint, not pillar: each breath tick knocks the player away
                    # from the dragon (its damage names the dragon), and one during the pillar's jump carries it off the
                    # block (live 2026-11-07 END-19 and END-20: pillar n=1 slid 1.4-1.5 blocks, 8 -> 2 -> dead)
                    why = (f"FIREBALL BURST near you: '{text}': its cloud forms there, ON YOU if it burst within 4 blocks, "
                           "and starts hurting in a second: sprint 6+ blocks away now (move keys=forward,sprint ticks=25), "
                           "not pillar (a breath tick during the jump knocks you off the block)")
                    with contextlib.suppress(Exception):
                        self._fireball_tick = ctx.clock.igt_ticks()
                for sound in runs:
                    if key.startswith(sound) or stem.startswith(sound):  # the stem when the text has no unique key
                        found[sound] = (text, getattr(line, "age_s", None))
                if (key.startswith("entity.ender_dragon") or stem.startswith("entity.ender_dragon")) and text not in heard:
                    heard.append(text)
            got_flap = found.get(DRAGON_FLAP)
            flap_trace.append("-" if got_flap is None else "?" if got_flap[1] is None else f"{got_flap[1]:.2f}")
            for sound in runs:
                got = found.get(sound)
                r = replayed(sound, got[1], now) if got is not None else False
                runs[sound] = runs[sound] + 1 if r else 0
                if sound == DRAGON_FLAP and r and got is not None and got[1] is not None:
                    # the new beat's game tick: this poll's, less its subtitle age scaled by the poll's own ticks per wall
                    # second (subtitle ages run in real time; lockstep runs the world at its own pace)
                    with contextlib.suppress(Exception):
                        tick_now = int(ctx.clock.igt_ticks())
                        prev = last.get(sound)
                        dt = now - prev[0] if prev is not None else 0.0
                        back = min(WAIT_PERCH_CHUNK, float(got[1]) / dt * WAIT_PERCH_CHUNK) if dt > 1e-3 else 0.0
                        est = int(round(tick_now - back))
                        if not flaps or est - flaps[-1] > 4:
                            flaps = (flaps + [est])[-4:]
                last[sound] = (now, got[1]) if got is not None else (now, None)
            growl = found.get(DRAGON_GROWL)
            seen_growl = seen_growl + 1 if growl is not None and growl[1] is None else 0
            if why is None and (runs[DRAGON_GROWL] >= PERCH_POLLS or seen_growl >= PERCH_POLLS + 1):
                why = f"PERCHED: '{growl[0] if growl else 'Dragon growls'}' goes on (the perched dragon roars at a player within 20 blocks)"
            if why is None and runs[DRAGON_FLAP] >= PERCH_POLLS:
                text = found[DRAGON_FLAP][0]
                why = (f"PERCHED: '{text}' beats every half second (a sitting dragon's wings; in flight they beat every 2 s or so): "
                       "it is on the fountain now: be within 20 blocks of it within 5 seconds of its landing; if you cannot, it then "
                       "CHARGES at you: sprint 8+ blocks sideways about 4 seconds after it sat")
            if why is None and len(flaps) >= 3:
                gaps = [flaps[-1] - flaps[-2], flaps[-2] - flaps[-3]]
                if all(LANDING_FLAP_TICKS[0] <= g <= LANDING_FLAP_TICKS[1] for g in gaps):
                    why = (f"LANDING: 'Dragon flaps' every {gaps[0]}-{gaps[1]} ticks (a dragon slowing down over the fountain beats "
                           "faster; in flight every 30-55): it is coming down onto the fountain and sits in about 10-15 seconds, "
                           "its head reaching the pillar's top in the last 2: get to your stance NOW")
                    flaps = []
            if why is None and h0 is not None and s.health is not None and s.health < h0:
                why = (f"HURT: health {h0:g} -> {s.health:g} (purple cloud? sprint 6+ blocks out of it at once, toward a clear side or "
                       "away from the dragon (each breath tick knocks you away from it too); not pillar: a breath tick during "
                       "the jump knocks you off the block)")
                with contextlib.suppress(Exception):  # the next move out is an escape (drops up to END_ESCAPE_DROP, no
                    self._fireball_tick = ctx.clock.igt_ticks()  # gap look-ahead by the fountain), as after a shot
            if why is not None:
                break
        with contextlib.suppress(Exception):
            self._perch_runs = (ctx.clock.igt_ticks(), dict(last), dict(runs), seen_growl, list(flaps)) if why is None else None
        if why is not None and why.startswith(("LANDING", "PERCHED")):
            with contextlib.suppress(Exception):
                self._landing_heard = int(ctx.clock.igt_ticks())  # landing_strike's go-ahead (STRIKE_EAR_TICKS)
        hp["notes"].append(f"wait_perch: {why or f'no perch in {waited} ticks'} after {waited} ticks" + (f"; heard {', '.join(heard[:4])}" if heard else "")
                           + (f" [flap ages by poll: {','.join(flap_trace[-12:])}]" if any(t != "-" for t in flap_trace) else ""))
        if why is not None and why.startswith(("HURT", "FIREBALL")):
            with contextlib.suppress(Exception):  # where the clouds are, before the dodge is decided (information only)
                await self._breath_check(ctx, mc, hp)
        return None

    async def _views_fast(self, ctx: SkillContext, start: tuple[float, float], views: list[tuple[float, float]], *, names: list[str], mc: Any = None) -> dict[str, float | None]:
        """Breath magenta in frames looked at by plain relative turns from ``start`` (yaw, pitch), one capture each, the
        view turned back after: no read between the turns. Under lockstep a read after a turn passes a tick (the
        crosshair ray follows a turn only on the next tick), and the frames need no crosshair: breath_check's five views
        cost 5-31 ticks (median ~13) through _probe_look, a breath tick's worth while standing in a cloud (live 2026-11-07
        END-37: hit by a burst, breath_check first, 15 -> 9, dead on the way out)."""
        # and with the world frozen for all of it: outside a frozen read the world runs in real time during a call, and
        # five turns and captures take ~0.5 s of wall time (live END-38 after the read fix: breath_check still 10 ticks);
        # the camera turns on the client's render thread while the server is frozen
        fr = getattr(mc, "frozen_reads", None) if mc is not None else None
        if fr is None:
            return await self._views_turned(ctx, start, views, names=names)
        async with fr():
            with contextlib.suppress(Exception):
                await mc.freeze()
            return await self._views_turned(ctx, start, views, names=names)

    async def _views_turned(self, ctx: SkillContext, start: tuple[float, float], views: list[tuple[float, float]], *, names: list[str]) -> dict[str, float | None]:
        cy, cp = start
        seen: dict[str, float | None] = {}
        try:
            for name, (yaw, pitch) in zip(names, views):
                pitch = max(-89.9, min(89.9, pitch))
                with contextlib.suppress(Exception):
                    await ctx.body.look(float(wrap_degrees(yaw - cy)), float(pitch - cp), LookMode.REL)
                    cy, cp = yaw, pitch
                px = None
                with contextlib.suppress(Exception):
                    await ctx.body.capture()
                    px = getattr(getattr(ctx.body, "last_frame", None), "pixels", None)
                seen[name] = breath_fraction(px) if px is not None else None
        finally:
            with contextlib.suppress(Exception):
                await ctx.body.look(float(wrap_degrees(start[0] - cy)), float(start[1] - cp), LookMode.REL)
        return seen

    async def _still_in_breath(self, ctx: SkillContext, mc: Any, ticks: int) -> str | None:
        """In the End, before a use that stands the player still (eating: 35 ticks), one look straight down for breath
        magenta (no game time in lockstep; the view goes back): the reason to refuse, or None. Live 2026-11-07 END-29:
        out of one cloud at 9 health it ate at the edge of another, 9 -> 3 -> dead."""
        s0 = await frozen_snap(mc)
        if getattr(s0, "dimension", None) is not Dimension.END or getattr(s0, "facing", None) is None:
            return None
        y0, p0 = float(s0.facing.yaw), float(s0.facing.pitch)
        frac = (await self._views_fast(ctx, (y0, p0), [(y0, 89.0)], names=["below"], mc=mc)).get("below")
        if frac is None or frac < BREATH_MIN:
            return None
        return (f"PURPLE UNDER YOU ({100 * frac:.1f}% of the view straight down): use ticks={ticks} would stand you still in the "
                "dragon's breath (END-29 ate at a cloud's edge, 9 -> 3 -> dead): sprint 6+ blocks to a clear side first "
                "(breath_check names them), then eat")

    async def _breath_check(self, ctx: SkillContext, mc: Any, hp: dict[str, Any]) -> Outcome | None:
        """``breath_check`` (the user 2026-10-30: a quick top-down look for the dragon's breath): one frame of the ground a
        few blocks out north, east, south and west (pitch BREATH_PITCH) and one straight down, each measured for breath
        magenta (:func:`breath_fraction`), the facing put back. Notes where the clouds lie and which ways are clear.
        Looks only, by plain turns with no read between them (a read after a turn passes a lockstep tick): about one tick
        (END-12 and END-13 died dodging clouds they could not see)."""
        s0 = await frozen_snap(mc)
        if getattr(s0, "dimension", None) is not Dimension.END:
            return Outcome.failed(ctx.call, "direct.primitive_error", "breath_check is for the End only")
        facing = getattr(s0, "facing", None)
        if facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "breath_check: facing unknown")
        y0, p0 = float(facing.yaw), float(facing.pitch)
        views = (("north", 180.0, BREATH_PITCH), ("east", -90.0, BREATH_PITCH), ("south", 0.0, BREATH_PITCH), ("west", 90.0, BREATH_PITCH), ("below", y0, 89.0))
        seen = await self._views_fast(ctx, (y0, p0), [(yaw, pitch) for _n, yaw, pitch in views], names=[n for n, _y, _p in views], mc=mc)
        if all(v is None for v in seen.values()):
            hp["notes"].append("breath_check: no frame to read")
            return None
        parts = [f"{k} {'?' if v is None else f'{100 * v:.1f}%'}" for k, v in seen.items()]
        clouds = [k for k, v in seen.items() if v is not None and v >= BREATH_MIN]
        clear = [k for k, v in seen.items() if k != "below" and v is not None and v < BREATH_MIN]
        pos = getattr(s0, "position", None)
        floor = float(self.__dict__.get("_end_y0") or END_Y0_GUESS)
        in_pit = pos is not None and math.hypot(float(pos.x), float(pos.z)) < 3.0 and float(pos.y) < floor + 1.5
        if in_pit:  # one block up in the pit the perched dragon's wings shove you out (bench: never on the pit floor)
            under = ("PURPLE UNDER YOU, in the pit: move at once to a clear pit cell, or out over the ring on a clear side "
                     "if the dragon is not over the pillar; no pillar or jump while it is over the pillar (one block up, its "
                     "wings shove you out of the pit); ")
        else:
            under = ("PURPLE UNDER YOU: on the ground in it, sprint out at once, 6+ blocks (move keys=forward,sprint "
                     "ticks=25) toward a clear side, or away from the dragon when none is clear; not pillar (a breath tick "
                     "during the jump knocks you off the block); on a pillar a block or more above the purple you are "
                     "already out of it: stay; ")
        verdict = (under if "below" in clouds else "") + (f"breath {', '.join(c for c in clouds if c != 'below')}" if any(c != "below" for c in clouds) else "no breath around")
        hp["notes"].append(f"breath_check: {verdict}; clear: {', '.join(clear) or 'none'} ({'; '.join(parts)} of each view purple)")
        if "below" in clouds:  # the next move out is an escape, as after a fireball (live 2026-10-30 END-14: at 20 health a
            with contextlib.suppress(Exception):  # sprint out of the cloud was a calm move, stopped at a 4-block drop: 20 -> 14)
                self._fireball_tick = ctx.clock.igt_ticks()
            # the queued actions after it stop: the pilot decides the way out at once (live 2026-11-11 END-97: goto_cell
            # into the cell, breath_check "PURPLE UNDER YOU, in the pit", then the queued wait_perch stood in it, 11 -> 6)
            return Outcome.failed(ctx.call, "direct.breath_under", "breath_check: PURPLE UNDER YOU: the queued actions stopped; get out of it now (the breath_check note says which ways are clear)")
        return None

    async def _bed_bomb(self, ctx: SkillContext, mc: Any, n: int, hp: dict[str, Any], slots: tuple[int, ...] = ()) -> Outcome | None:
        """``bed_bomb n``: from the stance, up to n beds END_BED_GAP_TICKS apart, each placed facing east and clicked: the
        first on the ground spot W (kept to ~50 or less, so the dragon stays perched), the rest on the floating spot S
        beside the column (the strong one; the third goes off 10 ticks into the takeoff). Stops under 8 health, with no
        bed in the hotbar, when the first bed did not hurt the dragon (its head is not over the spots), or when a bed is gone
        the tick after its placing (the dragon's head is in the spot and breaks it: the rest are kept)."""
        # stood up for the burst (_end_stance): from a crouched eye (0.35 lower) the S ray crosses the shield's top a
        # hundredth of a block clear, so it lands on the shield (live 2026-11-07 END-48, crouched in the pit as the goal
        # says: "the S spot is not in view (aimed at obsidian 4,65,0)" three times at a perch, no damage)
        got = await self._end_stance(ctx, mc, "bed_bomb", END_STANCE, 1, "in the fountain's pit, 2 east of the pillar on its east-west line, one block lower than the ground", hp)
        if isinstance(got, Outcome):
            return got
        s, y0 = got

        def rel(c: tuple[int, int, int]) -> tuple[int, int, int]:
            return (c[0], y0 + c[1], c[2])

        spots = {name: (rel(foot), rel(owner), (pt[0], y0 + pt[1], pt[2])) for name, (foot, owner, pt) in (("W", END_BED_W), ("S", END_BED_S))}
        h0 = s.health
        blasts: list[str] = []

        async def dragon_bar() -> float | None:
            """The boss bar's fill (the dragon's HP / 200), or None unread."""
            with contextlib.suppress(Exception):
                await ctx.body.capture()
                r = ctx.views.latest().bossbar
                v = r.value_or_none() if r.known else None
                if v is not None:
                    return float(v.fraction)
            return None

        async def aim_place(spot: str) -> tuple[str, Any]:
            """Aim at the spot's click point (one punch first if a blast left fire in the way): ("bed", s) a bed is
            already on the foot, ("place", s) the clicked block is in view, ("blocked", s) neither."""
            foot, owner, pt = spots[spot]
            # the aim again from the nearer facing, then a point higher on the same face: the first long turn can settle
            # a little off, onto the shield's top edge just under the S ray (live 2026-10-30 END-15: "S not in view"
            # twice at a perched roar; the pilot's own retry then put two beds on the head, 200 -> 104)
            points = (pt, pt, (pt[0], pt[1] + 0.15, pt[2]))
            punched = False
            for q in points:
                s2 = await self._aim_at(ctx, mc, q)
                tb, bid = s2.targeted_block, str(getattr(s2, "targeted_block_id", "") or "")
                if tb is not None and bid.endswith(":fire") and not punched:
                    # a blast leaves fire about (live 2026-10-30 END-6: bed 2 found fire on the spot): one punch puts it out
                    punched = True
                    await mc.ensure_running()
                    await mc.set_keys(KeyState(attack=True))
                    await mc.wait(1)
                    await mc.set_keys(KeyState())
                    s2 = await self._aim_at(ctx, mc, q)
                    tb, bid = s2.targeted_block, str(getattr(s2, "targeted_block_id", "") or "")
                if tb is not None and (tb.x, tb.y, tb.z) == foot and bid.endswith("_bed"):
                    return "bed", s2
                if tb is not None and (tb.x, tb.y, tb.z) == owner and not bid.endswith(":air"):
                    return "place", s2
            return "blocked", s2

        async def check_foot(foot: tuple[int, int, int]) -> Any:
            """The foot cell read over its west face: the snapshot of the first aim that meets the cell itself (a bed, fire,
            or another block), else the last. High on the bed first: from the stance's east edge (x 2.8) a ray to the
            face under ~0.32 up grazes the shield's top and stops there (live 2026-11-08 END-52: a bed stood on S, its
            check at 0.3 up met the shield, bed_bomb said "no bed left in the hotbar", and the pilot clicked it by hand)."""
            s2 = None
            for dy in (0.42, 0.5, 0.3):  # a bed is 0.5625 high
                s2 = await self._aim_at(ctx, mc, (foot[0] + 0.02, foot[1] + dy, foot[2] + 0.5))
                tb2 = s2.targeted_block
                if tb2 is not None and (tb2.x, tb2.y, tb2.z) == foot:
                    return s2
            return s2

        bar0 = bar = await dragon_bar()
        tried: set[int] = set()  # unknown hotbar slots already used (a bed is used up by its click)
        last_blast: int | None = None
        w_left = True  # the ground spot is cratered by its own blast: one bed there
        k = 0
        while k < n:
            s = await frozen_snap(mc)
            if s.health is not None and s.health < 8:
                blasts.append(f"stopped at {s.health:g} health")
                break
            rows = list(getattr(s, "hotbar", None) or ())
            # the slots the model named (it sees "White Bed" over the hotbar when one is held; live 2026-10-30 END-10: the
            # HUD read every bed as end stone, so neither a bed nor an unknown slot was found, perched dragon roaring)
            idx = next((i for i in slots if i not in tried and 0 <= i < 9), None)
            if idx is None:
                idx = next((i for i, r in enumerate(rows) if i not in tried and str(getattr(getattr(r, "stack", None), "item", "") or "").endswith("_bed")), None)
            if idx is None:
                # the HUD has no bed icon yet: a bed reads as an unknown slot (live 2026-10-30 END-6: perched dragon, head
                # over the spot, "no bed left in the hotbar" with four beds in it). Try the unknown slots in turn; the
                # placement is checked on F3 (a bed at the foot cell) before the click
                idx = next((i for i, r in enumerate(rows) if i not in tried and str(getattr(r, "state", "")) in ("unknown", "SlotState.UNKNOWN")), None)
            if idx is None:
                blasts.append("no bed left in the hotbar")
                break
            tried.add(idx)
            held = idx < len(rows) and str(getattr(rows[idx], "state", "")) not in ("empty", "SlotState.EMPTY")
            await mc.ensure_running()
            await ctx.body.select_slot(idx)
            await mc.wait(1)
            spot = "W" if k == 0 and w_left else "S"
            got_aim, s = await aim_place(spot)
            if got_aim == "blocked" and spot == "W":
                w_left, spot = False, "S"
                tb, bid = s.targeted_block, str(getattr(s, "targeted_block_id", "") or "")
                blasts.append(f"the ground spot W was not in view (aimed at {bid or 'nothing'} {None if tb is None else (tb.x, tb.y, tb.z)}): S first")
                got_aim, s = await aim_place(spot)
            foot = spots[spot][0]
            if got_aim == "blocked":
                tb, bid = s.targeted_block, str(getattr(s, "targeted_block_id", "") or "")
                blasts.append(f"bed {k + 1}: the {spot} spot is not in view (aimed at {bid or 'nothing'} {None if tb is None else (tb.x, tb.y, tb.z)}): run bed_setup")
                break
            if got_aim == "place":
                await mc.ensure_running()
                await ctx.body.use(1)
                await mc.wait(1)
            s = await check_foot(foot)
            tb, bid = s.targeted_block, str(getattr(s, "targeted_block_id", "") or "")
            if tb is not None and (tb.x, tb.y, tb.z) == foot and bid.endswith(":fire"):
                # a blast's fire burns in the foot cell itself (live 2026-10-30 END-11: ground under the S foot in that
                # world; bed 3 "not placed", the dragon lifting off at 128 HP): punch it out and place again, once
                s = await self._aim_at(ctx, mc, (foot[0] + 0.5, foot[1] + 0.02, foot[2] + 0.5))
                await mc.ensure_running()
                await mc.set_keys(KeyState(attack=True))
                await mc.wait(1)
                await mc.set_keys(KeyState())
                got_aim, s = await aim_place(spot)
                if got_aim == "place":
                    await mc.ensure_running()
                    await ctx.body.use(1)
                    await mc.wait(1)
                s = await check_foot(foot)
                tb, bid = s.targeted_block, str(getattr(s, "targeted_block_id", "") or "")
            if tb is None or (tb.x, tb.y, tb.z) != foot or not bid.endswith("_bed"):
                if tb is not None and (tb.x, tb.y, tb.z) == foot and not bid.endswith(":air"):
                    blasts.append(f"bed {k + 1}: hotbar slot {idx + 1} placed {bid} on the {spot} spot, not a bed: mine it off, then bed_bomb again")
                    break
                after = list(getattr(s, "hotbar", None) or ())
                if got_aim == "place" and held and idx < len(after) and str(getattr(after[idx], "state", "")) in ("empty", "SlotState.EMPTY"):
                    # the slot's item went into the world and nothing stands at the foot: the perched dragon's head or neck
                    # is in the spot and broke the bed the next tick, unexploded (1.16.1 EnderDragon.checkWalls). Live
                    # 2026-11-07 END-51: perched low, it took all 7 beds off S this way, one per slot ("no bed left in the
                    # hotbar" twice, the dragon at 200), each eaten bed read as a slot that held none
                    # beds left in the hotbar: read as beds, or named by the model and not read empty (live 2026-11-08 END-52:
                    # "about 1 in the hotbar" counted a named slot that held nothing; the next bomb found no bed)
                    left = sum(1 for i, r in enumerate(after) if i != idx and (str(getattr(getattr(r, "stack", None), "item", "") or "").endswith("_bed")
                                                                             or i in slots and i not in tried and str(getattr(r, "state", "")) not in ("empty", "SlotState.EMPTY")))
                    blasts.append(f"bed {k + 1}: placed on the {spot} spot and gone the next tick, no blast (hotbar slot {idx + 1} emptied): the dragon's head or "
                                  f"neck is IN that spot (perched, it breaks every block it touches, beds too; it sat low this perch). Stopped: every bed on "
                                  f"{spot} goes the same way while it sits like this. Keep the rest for its next perch"
                                  + (f" (perhaps {left} still in the hotbar)" if left else "")
                                  + ": before then move the inventory's beds into the hotbar (inventory open, shift-click each bed slot)"
                                  + ("" if spot == "W" else "; the ground spot W (foot 5 east 2 south, on the ground) is one block lower, below its head"))
                    break
                if idx in slots or (idx < len(rows) and str(getattr(rows[idx], "state", "")) in ("unknown", "SlotState.UNKNOWN")):
                    continue  # that slot held no bed (nothing placed): the next
                blasts.append(f"bed {k + 1}: not placed on the {spot} spot (the foot cell shows {bid or 'nothing'})")
                break
            hb = s.health
            if last_blast is not None:  # as soon as the dragon's hurt cooldown allows, no later
                await mc.wait(max(0, END_BED_GAP_TICKS - (ctx.clock.igt_ticks() - last_blast)))
            await mc.ensure_running()
            await ctx.body.use(1)
            last_blast = ctx.clock.igt_ticks()
            if spot == "W":
                w_left = False
            await mc.wait(2)
            s = await frozen_snap(mc)
            after = await dragon_bar()
            hit = "" if after is None or bar is None else f", dragon {bar * 200:.0f} -> {after * 200:.0f} HP"
            blasts.append((f"bed {k + 1} ({spot}) exploded (health {hb:g} -> {s.health:g}" if hb is not None and s.health is not None else f"bed {k + 1} ({spot}) exploded (") + hit + ")")
            k += 1
            if after is not None and after <= 0.0:
                blasts.append("the dragon's bar is empty: it is dying")
                break
            if k == 1 and after is not None and bar is not None and (bar - after) * 200.0 < BED_MISS_HP:
                # the first blast barely hurt it: the head is not over the spots (the beds are the kill: keep them; live
                # 2026-10-30 END-13: 8, 8, 0 with the head 6 blocks south of the spots, three beds gone)
                blasts.append(f"the first bed took only {(bar - after) * 200.0:.0f}: its head is not over the spots (5-6 east of the pillar, by the column). "
                              "Stay in the pit until its head hangs low over the column (at a later roar), then bed_bomb again")
                break
            bar = after if after is not None else bar
        bar_note = "" if bar0 is None or bar is None else f"; dragon {bar0 * 200:.0f} -> {bar * 200:.0f} HP"
        hp["notes"].append(f"bed_bomb: {'; '.join(blasts)}" + (f"; health {h0:g} -> {s.health:g}" if h0 is not None and s.health is not None else "") + bar_note)
        return None

    async def _landing_setup(self, ctx: SkillContext, mc: Any, hp: dict[str, Any]) -> Outcome | None:
        """``landing_setup``: from the pit cell LAND_STANCE, the landing strike's cover: a 2-high obsidian wall in the pit
        cell north of it (LAND_WALL), each block clicked on the one below and checked on F3; built blocks are kept. Behind
        it a bed beside the pillar's top costs the player 2-3 (bench E2c), unshielded 10-12."""
        got = await self._end_stance(ctx, mc, "landing_setup", LAND_STANCE, 1, "in the fountain's pit, 1 east and 2 south of the pillar", hp)
        if isinstance(got, Outcome):
            return got
        s, y0 = got
        if s.hotbar_index_of("minecraft:obsidian") is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "landing_setup: no obsidian in the hotbar (it needs 2)")
        done: list[str] = []
        for rel in LAND_WALL:
            c = (rel[0], y0 + rel[1], rel[2])
            sup = (c[0], c[1] - 1, c[2])
            s2 = await self._aim_at(ctx, mc, (c[0] + 0.5, c[1] + 1.0, c[2] + 0.5))
            tb, bid = s2.targeted_block, str(getattr(s2, "targeted_block_id", "") or "")
            if tb is not None and (tb.x, tb.y, tb.z) == c:
                if bid.endswith("obsidian"):
                    continue
                if not bid.endswith((":air", ":fire")):
                    return Outcome.failed(ctx.call, "direct.primitive_error", f"landing_setup: {c[0]},{c[1]},{c[2]} holds {bid}: mine it first; done: {', '.join(done) or 'nothing'}")
            s2 = await self._aim_at(ctx, mc, (sup[0] + 0.5, sup[1] + 1.0, sup[2] + 0.5))
            tb = s2.targeted_block
            slot = s2.hotbar_index_of("minecraft:obsidian")
            if tb is None or (tb.x, tb.y, tb.z) != sup or slot is None:
                return Outcome.failed(ctx.call, "direct.primitive_error", f"landing_setup: the top of {sup[0]},{sup[1]},{sup[2]} is not in view to place on "
                                      f"(aimed at {getattr(s2, 'targeted_block_id', None)}); done: {', '.join(done) or 'nothing'}")
            await mc.ensure_running()
            await ctx.body.select_slot(int(slot))
            await ctx.body.use(1)
            await mc.wait(2)
            s2 = await self._aim_at(ctx, mc, (c[0] + 0.5, c[1] + 1.0, c[2] + 0.5))
            tb, bid = s2.targeted_block, str(getattr(s2, "targeted_block_id", "") or "")
            if tb is None or (tb.x, tb.y, tb.z) != c or not bid.endswith("obsidian"):
                return Outcome.failed(ctx.call, "direct.primitive_error", f"landing_setup: obsidian into {c[0]},{c[1]},{c[2]} did not go there; done: {', '.join(done) or 'nothing'}")
            done.append(f"obsidian {c[0]},{c[1]},{c[2]}")
        hp["notes"].append(f"landing_setup: ready ({', '.join(done) or 'already built'}): the wall at {LAND_WALL[0][0]},{y0 + 1}-{y0 + 2},{LAND_WALL[0][2]}; "
                           f"the strike's stance: pit cell {LAND_STANCE[0]},{y0 + 1},{LAND_STANCE[1]}")
        return None

    async def _landing_bomb(self, ctx: SkillContext, mc: Any, n: int, hp: dict[str, Any], slots: tuple[int, ...] = (), arm_only: bool = False) -> Outcome | None:
        """``landing_bomb n``: from the pit cell LAND_STANCE, n beds (default 1) END_BED_GAP_TICKS apart, each floating
        beside the pillar's top bedrock (placed on its east face facing north: its head half 1 east, 1 north of the
        pillar, at the top's height) and clicked. For a dragon still LANDING with its head back within ~4.5 of that
        spot the blast is uncapped and its knockback holds it in the landing (bench, docs/END_RESEARCH.md).

        ARMED: a bed already waiting at the spot is clicked at once (about a tick from the call: the head moves 0.5-1
        block a tick, so placing first lost 4-6 ticks); after each blast the next bed is placed and left waiting, and
        pick block loads the one after into the hand. ``arm_only``: place (and load) only. Stops with no bed left or
        under 8 health."""
        got = await self._end_stance(ctx, mc, "landing_bomb", LAND_STANCE, 1, "in the fountain's pit, 1 east and 2 south of the pillar, behind the landing_setup wall", hp)
        if isinstance(got, Outcome):
            return got
        s, y0 = got
        foot = (LAND_BED[0][0], y0 + LAND_BED[0][1], LAND_BED[0][2])
        owner = (LAND_BED[1][0], y0 + LAND_BED[1][1], LAND_BED[1][2])
        pt = (LAND_BED[2][0], y0 + LAND_BED[2][1], LAND_BED[2][2])
        h0 = s.health
        notes: list[str] = []
        # to the back of the cell first: from its middle the rays to the pillar's top clear the wall's top edge by ~0.1, and
        # from 0.25 nearer the wall it blocks them all (live 2026-11-08 END-54: "east face is not in view (aimed at
        # obsidian 1,62,1)" twice). The ring behind stops the taps at the back
        for _ in range(8):
            s = await frozen_snap(mc)
            if s.position is None or s.facing is None or s.position.z - LAND_STANCE[1] >= LAND_BACK - 0.06:
                break
            yr = math.radians(float(s.facing.yaw))
            oz = LAND_STANCE[1] + LAND_BACK - s.position.z
            ox = LAND_STANCE[0] + 0.5 - s.position.x
            fwd = ox * -math.sin(yr) + oz * math.cos(yr)
            rgt = ox * -math.cos(yr) + oz * -math.sin(yr)
            keys = {k: True for k, on in (("forward", fwd > 0.08), ("back", fwd < -0.08), ("right", rgt > 0.08), ("left", rgt < -0.08)) if on}
            if not keys:
                break
            await mc.ensure_running()
            await mc.set_keys(KeyState(**keys))
            await mc.wait(1)
            await mc.set_keys(KeyState())
            await mc.wait(2)
        st: dict[str, Any] = {"loaded": None, "picks": 0, "tried": set()}

        async def dragon_bar() -> float | None:
            with contextlib.suppress(Exception):
                await ctx.body.capture()
                r = ctx.views.latest().bossbar
                v = r.value_or_none() if r.known else None
                if v is not None:
                    return float(v.fraction)
            return None

        async def aim_clear(q: tuple[float, float, float]) -> Any:
            """Aim at q; a blast's fire in the way is punched out once (a bed explosion sets fire about)."""
            s2 = await self._aim_at(ctx, mc, q)
            if str(getattr(s2, "targeted_block_id", "") or "").endswith(":fire"):
                await mc.ensure_running()
                await mc.set_keys(KeyState(attack=True))
                await mc.wait(1)
                await mc.set_keys(KeyState())
                s2 = await self._aim_at(ctx, mc, q)
            return s2

        async def bed_at_foot() -> tuple[bool, Any]:
            """(a bed waits at the spot, the snapshot): the foot cell read over its south face (seen from the stance, over
            the wall); the crosshair is left on the bed when there is one."""
            s2 = None
            for dy in (0.3, 0.42, 0.18):  # a bed is 0.5625 high
                s2 = await aim_clear((foot[0] + 0.5, foot[1] + dy, foot[2] + 0.98))
                tb2 = s2.targeted_block
                if tb2 is not None and (tb2.x, tb2.y, tb2.z) == foot:
                    return str(getattr(s2, "targeted_block_id", "") or "").endswith("_bed"), s2
            return False, s2

        async def arm() -> str | None:
            """A bed placed and left waiting at the spot, the next loaded by pick block: None, or why not."""
            for _ in range(9):  # slots that turn out to hold no bed are skipped
                s2 = await frozen_snap(mc)
                rows = list(getattr(s2, "hotbar", None) or ())
                idx, st["loaded"] = st["loaded"], None
                tried = st["tried"]
                if idx is None:
                    idx = next((i for i in slots if i not in tried and 0 <= i < 9), None)
                if idx is None:
                    idx = next((i for i, r in enumerate(rows) if i not in tried and str(getattr(getattr(r, "stack", None), "item", "") or "").endswith("_bed")), None)
                if idx is None:
                    idx = next((i for i, r in enumerate(rows) if i not in tried and str(getattr(r, "state", "")) in ("unknown", "SlotState.UNKNOWN")), None)
                if idx is None:
                    return "no bed left in the hotbar" + ("; any left in the inventory need a bed in view to pick from, or the inventory screen" if st["picks"] else "")
                tried.add(idx)
                held = idx < len(rows) and str(getattr(rows[idx], "state", "")) not in ("empty", "SlotState.EMPTY")
                await mc.ensure_running()
                await ctx.body.select_slot(idx)
                await mc.wait(1)
                for q in ((pt[0], pt[1] + 0.3, pt[2]), (pt[0], pt[1] + 0.42, pt[2] - 0.2), pt):  # high on the face first: over the wall
                    s2 = await aim_clear(q)
                    tb = s2.targeted_block
                    if tb is not None and (tb.x, tb.y, tb.z) == owner:
                        break
                if tb is None or (tb.x, tb.y, tb.z) != owner:
                    return (f"the pillar's top block's east face is not in view (aimed at {getattr(s2, 'targeted_block_id', None)} "
                            f"{None if tb is None else (tb.x, tb.y, tb.z)}): stand in the cell, standing")
                await mc.ensure_running()
                await ctx.body.use(1)
                await mc.wait(1)
                ok, s2 = await bed_at_foot()
                tb, bid = s2.targeted_block, str(getattr(s2, "targeted_block_id", "") or "")
                if ok:
                    pick = getattr(ctx.body, "pick_block", None)  # the next bed into the emptied hand (1.16 survival pickSlot)
                    if pick is not None:
                        with contextlib.suppress(Exception):
                            await mc.ensure_running()
                            r = await pick()
                            await mc.wait(1)
                            s3 = await frozen_snap(mc)
                            sel = getattr(s3, "selected_slot", None)
                            after = list(getattr(s3, "hotbar", None) or ())
                            if getattr(r, "ok", True) and sel is not None and sel < len(after) and str(getattr(after[sel], "state", "")) not in ("empty", "SlotState.EMPTY"):
                                st["loaded"], st["picks"] = sel, st["picks"] + 1
                                tried.discard(sel)
                        await bed_at_foot()  # the crosshair back on the waiting bed
                    return None
                if tb is not None and (tb.x, tb.y, tb.z) == foot and not bid.endswith((":air", ":fire")):
                    return f"hotbar slot {idx + 1} placed {bid} beside the pillar's top, not a bed: mine it off, then landing_bomb again"
                after = list(getattr(s2, "hotbar", None) or ())
                if held and idx < len(after) and str(getattr(after[idx], "state", "")) in ("empty", "SlotState.EMPTY"):
                    # its head (or neck) is in the spot and breaks what is placed there: stop and keep the rest (live
                    # 2026-11-08 END-58: one call placed three beds into a sitting dragon's head, gone each next tick;
                    # four of its seven beds went that way and the strike that hit then had none left)
                    return "a bed was placed and gone the next tick (the dragon's head is IN the spot): the rest kept; arm again once it has lifted off"
                if idx in slots or (idx < len(rows) and str(getattr(rows[idx], "state", "")) in ("unknown", "SlotState.UNKNOWN")):
                    continue  # that slot held no bed
                return f"not placed beside the pillar's top (the foot cell shows {bid or 'nothing'})"
            return "no bed placed after 9 tries"

        bar0 = bar = await dragon_bar()
        waiting, s = await bed_at_foot()
        if arm_only:
            why = None if waiting else await arm()
            notes.append(why or ("a bed already waits beside the pillar's top" if waiting else "armed: a bed waits beside the pillar's top, the next in hand"))
        else:
            last_blast: int | None = None
            k = 0
            while k < n:
                s = await frozen_snap(mc)
                if s.health is not None and s.health < 8:
                    notes.append(f"stopped at {s.health:g} health")
                    break
                if not waiting:
                    why = await arm()
                    if why is not None:
                        notes.append(f"bed {k + 1}: {why}")
                        break
                    waiting, s = True, await frozen_snap(mc)
                if last_blast is not None:
                    await mc.wait(max(0, END_BED_GAP_TICKS - (ctx.clock.igt_ticks() - last_blast)))
                hb = s.health
                await mc.ensure_running()
                await ctx.body.use(1)  # the crosshair rests on the waiting bed
                last_blast = ctx.clock.igt_ticks()
                waiting = False
                await mc.wait(2)
                s = await frozen_snap(mc)
                after_bar = await dragon_bar()
                hit = "" if after_bar is None or bar is None else f", dragon {bar * 200:.0f} -> {after_bar * 200:.0f} HP"
                notes.append((f"bed {k + 1} exploded (health {hb:g} -> {s.health:g}" if hb is not None and s.health is not None else f"bed {k + 1} exploded (") + hit + ")")
                k += 1
                if after_bar is not None and after_bar <= 0.0:
                    notes.append("the dragon's bar is empty: it is dying")
                    break
                bar = after_bar if after_bar is not None else bar
            else:
                why = await arm()  # the next one waits for the next call
                notes.append("the next bed waits beside the pillar's top" if why is None else f"not re-armed: {why}")
        if st["picks"]:
            notes.append(f"{st['picks']} bed(s) loaded from the inventory by pick block")
        bar_note = "" if bar0 is None or bar is None else f"; dragon {bar0 * 200:.0f} -> {bar * 200:.0f} HP"
        s = await frozen_snap(mc)
        hp["notes"].append(f"landing_bomb: {'; '.join(notes)}" + (f"; health {h0:g} -> {s.health:g}" if h0 is not None and s.health is not None else "") + bar_note)
        return None

    async def _end_hitboxes(self, ctx: SkillContext, mc: Any, hp: dict[str, Any]) -> bool:
        """RSG_END_HITBOXES=1 (study track 2, docs/END_RESEARCH.md): entity hitboxes (F3+B) on for the landing strike, as
        runners watch the one-cycle, so the dragon's head is a green box. F3+B is a toggle and the client keeps it across
        restarts, so each press is checked against the game's own chat line ("[Debug]: Hitboxes: shown" / "hidden") and
        pressed again on "hidden". True only when the chat said shown this session (then the hitbox-trained detector,
        RSG_LANDING_DETECTOR_HITBOX, times the strike); otherwise the default detector, which never saw hitboxes."""
        if os.environ.get("RSG_END_HITBOXES", "0") in ("", "0"):
            return False
        if self.__dict__.get("_hitboxes_shown"):
            return True
        if self.__dict__.get("_hitboxes_tries", 0) >= 2:
            return False
        from rsg.core.input_policy import Chord

        for _ in range(2):
            self._hitboxes_tries = self.__dict__.get("_hitboxes_tries", 0) + 1
            with contextlib.suppress(Exception):
                await mc.ensure_running()
                r = await ctx.body.press_chord(Chord.F3_B)
                if not getattr(r, "ok", False):
                    hp["notes"].append(f"F3+B refused ({getattr(r, 'reason', '?')}): strike with the default detector")
                    return False
                await mc.wait(2)
            said = None
            with contextlib.suppress(Exception):
                s = await mc.snap(ObsChannel.CHAT)
                for line in reversed(list(getattr(s, "chat", None) or ())):
                    t = str(getattr(getattr(line, "text", None), "text", None) or getattr(line, "text", "") or "")
                    if "itboxes" in t:
                        said = "shown" if "shown" in t else "hidden" if "hidden" in t else None
                        break
            if said == "shown":
                self._hitboxes_shown = True
                hp["notes"].append("hitboxes on (F3+B; the chat says shown): the dragon's parts show as green boxes")
                return True
            if said != "hidden":
                if self.__dict__.get("_hitboxes_tries", 0) == 1:
                    # the first press of a session, unread: the End loop launches a fresh client each attempt and a fresh
                    # client starts with hitboxes off, so this press turned them on. The default detector on hitbox frames
                    # would be the worst pairing (it never saw them)
                    self._hitboxes_shown = True
                    hp["notes"].append("hitboxes on (F3+B pressed once from a fresh client; the chat line was not read)")
                    return True
                hp["notes"].append("F3+B pressed; the chat line was not read, so the hitbox state is unknown: strike with the default detector")
                return False
        return False

    async def _landing_strike(self, ctx: SkillContext, mc: Any, ticks: int, hp: dict[str, Any], slots: tuple[int, ...] = ()) -> Outcome | None:
        """``landing_strike ticks``: the whole landing strike, timed by the head detector (rsg.perception.landing_head):
        from LAND_STANCE, a bed armed beside the pillar's top, the watch view LAND_LOOK, then a tick at a time: the frame,
        P(the head within ~4.5 of the spot), and the waiting bed fired (landing_bomb: clicked, the next put in place) each
        time it is high enough, END_BED_GAP_TICKS apart. Ends when the dragon's bar is empty, the beds run out, health
        falls under 8, or ``ticks`` pass. Bench (head-timed by the oracle): 6-7 such blasts killed a landing dragon in
        70 of 70 landings; the detector timing is weaker (docs/END_RESEARCH.md E9-E11)."""
        got = await self._end_stance(ctx, mc, "landing_strike", LAND_STANCE, 1, "in the fountain's pit, 1 east and 2 south of the pillar, behind the landing_setup wall", hp)
        if isinstance(got, Outcome):
            return got
        y0 = got[1]
        heard = self.__dict__.get("_landing_heard")
        now0 = int(ctx.clock.igt_ticks())
        if heard is None or now0 - heard > STRIKE_EAR_TICKS:
            # live 2026-11-15 END: wait_perch said "no perch", the pilot saw the dragon pass low over the pillar ("quick
            # wingbeats and the body right over the fountain look like a landing"), called landing_strike in its holding
            # pattern, and three beds went off with the head 13-30 away; the player's health fell 20 -> 2
            return Outcome.failed(ctx.call, "direct.no_landing",
                                  "landing_strike: no LANDING or PERCHED heard lately (wait_perch reports it from the wingbeats: every 16-26 ticks as it "
                                  "comes down, against 30-55 in flight). A dragon passing low over the pillar is not landing: wait_perch first, "
                                  "and landing_strike when it says LANDING")
        hb = await self._end_hitboxes(ctx, mc, hp)
        key = "_landing_det_hb" if hb else "_landing_det"
        det = self.__dict__.get(key)
        if det is None:
            try:
                from rsg.perception.landing_head import LandingHeadDetector

                det = LandingHeadDetector(os.environ.get("RSG_LANDING_DETECTOR_HITBOX") if hb else None)
                self.__dict__[key] = det
            except Exception as exc:  # noqa: BLE001
                return Outcome.failed(ctx.call, "direct.primitive_error", f"landing_strike: no head detector here ({str(exc)[:120]}): strike by sight with landing_bomb")
        pix = getattr(ctx.body, "last_pixels", None)
        if pix is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "landing_strike: this body gives no frames: strike by sight with landing_bomb")
        notes: list[str] = []

        def sub_hp() -> dict[str, Any]:
            d = dict(hp)
            d["notes"] = []
            return d

        async def bomb(arm_only: bool) -> str:
            sh = sub_hp()
            await self._landing_bomb(ctx, mc, 1, sh, slots=slots, arm_only=arm_only)
            hp["sneak"] = sh.get("sneak", hp.get("sneak"))
            return " ".join(sh["notes"]).replace("landing_bomb: ", "")

        async def bar() -> float | None:
            with contextlib.suppress(Exception):
                r = ctx.views.latest().bossbar
                v = r.value_or_none() if r.known else None
                if v is not None:
                    return float(v.fraction)
            return None

        bed_cells = {(LAND_BED[0][0], y0 + LAND_BED[0][1], LAND_BED[0][2]), (LAND_BED[3][0], y0 + LAND_BED[3][1], LAND_BED[3][2])}
        owner = (LAND_BED[1][0], y0 + LAND_BED[1][1], LAND_BED[1][2])

        def covered(sn: Any) -> bool:
            """On the covered spot: the back of the strike's cell, on its centre line (2026-11-15 live: each blast's
            knockback moved the player 0.2-0.4 west, partly out of the wall's cover; with no step back between the fast
            re-arm's blasts they cost 2, then 4, then 6: 20 -> 2 health in three)."""
            p = getattr(sn, "position", None)
            return p is not None and abs(p.x - (LAND_STANCE[0] + 0.5)) <= FAST_COVER_TOL and p.z - LAND_STANCE[1] >= LAND_BACK - 0.06 - FAST_COVER_TOL

        async def fast() -> str | None:
            """Fire the waiting bed and put the next in place without turning (2026-11-15). From the watch view LAND_LOOK
            the crosshair's ray meets the waiting bed, and with it gone the pillar top's east face where the next goes:
            fire, place and pick block, a tick each. The turn-and-check landing_bomb took 13-15 ticks (lockstep, exact);
            the bench re-armed in 4, and a close hit's head is often still within 4.5 ten ticks later (live: 9 of 31).
            None when the crosshair is not on a waiting bed (landing_bomb does it all); a re-arm it cannot finish is
            handed to landing_bomb's arm."""
            s0 = await frozen_snap(mc)
            tb = s0.targeted_block
            if tb is None or (tb.x, tb.y, tb.z) not in bed_cells or not str(getattr(s0, "targeted_block_id", "") or "").endswith("_bed"):
                return None
            if not covered(s0):
                return None  # knocked off the covered spot: landing_bomb steps back into it first
            b0 = await bar()
            await mc.ensure_running()
            await ctx.body.use(1)
            await mc.wait(1)
            s1 = await frozen_snap(mc)
            b1 = await bar()
            hit = "" if b0 is None or b1 is None else f", dragon {b0 * 200:.0f} -> {b1 * 200:.0f} HP"
            out = [f"bed exploded (health {s0.health:g} -> {s1.health:g}{hit})" if s0.health is not None and s1.health is not None else f"bed exploded ({hit[2:]})"]
            if b1 is not None and b1 <= 0.0:
                return "; ".join(out + ["the dragon's bar is empty: it is dying"])
            sel = getattr(s1, "selected_slot", None)
            rows = list(getattr(s1, "hotbar", None) or ())
            in_hand = sel is not None and sel < len(rows) and str(getattr(getattr(rows[sel], "stack", None), "item", "") or "").endswith("_bed")
            tb1 = s1.targeted_block
            if in_hand and tb1 is not None and (tb1.x, tb1.y, tb1.z) == owner and covered(s1):
                await mc.ensure_running()
                await ctx.body.use(1)
                await mc.wait(1)
                s2 = await frozen_snap(mc)
                tb2 = s2.targeted_block
                if tb2 is not None and (tb2.x, tb2.y, tb2.z) in bed_cells and str(getattr(s2, "targeted_block_id", "") or "").endswith("_bed"):
                    pick = getattr(ctx.body, "pick_block", None)
                    loaded = False
                    if pick is not None:
                        with contextlib.suppress(Exception):
                            await mc.ensure_running()
                            await pick()
                            await mc.wait(1)
                            s3 = await frozen_snap(mc)
                            sel3 = getattr(s3, "selected_slot", None)
                            r3 = list(getattr(s3, "hotbar", None) or ())
                            loaded = sel3 is not None and sel3 < len(r3) and str(getattr(getattr(r3[sel3], "stack", None), "item", "") or "").endswith("_bed")
                    out.append("the next bed waits beside the pillar's top" + (", the one after in hand" if loaded else " (no more loaded by pick block)") + " (fast re-arm)")
                    return "; ".join(out)
            # the hand held no bed, or the face was not in the crosshair, or the bed did not stay: the full arm
            armed2 = await bomb(True)
            out.append(armed2 if "waits" in armed2 or "armed" in armed2 else f"not re-armed: {armed2}")
            return "; ".join(out)

        armed = await bomb(True)
        if "armed" not in armed and "already waits" not in armed:
            hp["notes"].append(f"landing_strike: not armed: {armed}")
            return None
        await self._probe_look(ctx, mc, LAND_LOOK[0], LAND_LOOK[1])
        det.reset()
        with contextlib.suppress(Exception):
            await ctx.body.capture()
        bar0 = await bar()
        base = (await frozen_snap(mc)).health  # health to watch (reset after each strike: its own blast costs 2-3)
        # RSG_LANDING_TRACE (operator, research loop): each tick's P as JSON lines, joined offline with the oracle's head
        # positions to measure the live detector as the bench does (END-61: 3 strikes in a landing against the bench's 6-11)
        trace = None
        tpath = os.environ.get("RSG_LANDING_TRACE")
        if tpath:
            with contextlib.suppress(Exception):
                trace = open(os.path.expanduser(tpath), "a", encoding="utf-8")
        try:
            return await self._landing_strike_loop(ctx, mc, ticks, hp, det, pix, bomb, bar, notes, bar0, base, trace, fast=fast)
        finally:
            if trace is not None:
                trace.close()

    async def _landing_strike_loop(self, ctx: SkillContext, mc: Any, ticks: int, hp: dict[str, Any], det: Any, pix: Any, bomb: Any,
                                   bar: Any, notes: list[str], bar0: float | None, base: float | None, trace: Any, fast: Any = None) -> Outcome | None:
        last_fire: int | None = None
        last_hash: int | None = None
        frames_dir: str | None = None
        call_tag = f"{int(time.time())}"
        if trace is not None:
            with contextlib.suppress(Exception):
                fd = os.environ.get("RSG_LANDING_FRAMES") or os.path.join(os.path.dirname(os.path.abspath(trace.name)), "landing_frames")
                os.makedirs(fd, exist_ok=True)
                frames_dir = fd
        best = 0.0
        waited = fired = 0
        why = f"{ticks} ticks passed"

        def lt_now() -> int | None:
            """The lockstep ticker's exact tick count (the clock's igt is coarse: 2026-11-11, it drifted up to ~47
            ticks within a strike call), or None off lockstep."""
            t = getattr(getattr(mc, "lockstep", None), "ticks", None)
            return int(t) if isinstance(t, int) else None

        while waited < ticks:
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
            await mc.ensure_running()
            await mc.wait(1)
            waited += 1
            with contextlib.suppress(Exception):
                await ctx.body.capture()
            img = pix()
            if img is None:
                continue
            p_near = det.p_near(img)
            best = max(best, p_near)
            now = ctx.clock.igt_ticks()
            if trace is not None:
                with contextlib.suppress(Exception):
                    # a coarse hash of the frame: a frame equal to the previous one is a two-frame model's zero motion
                    # (2026-11-09: live P ~0 with the head within 4.5 where the bench's is > 0.9)
                    fh = hash(img[::16, ::16].tobytes())
                    fr = getattr(ctx.body, "last_frame", None)
                    row = {"igt": now, "p": round(p_near, 4), "waited": waited, "fired": fired, "dup": fh == last_hash,
                           "shape": list(img.shape), "fid": getattr(fr, "frame_id", None), "lt": lt_now()}
                    if frames_dir is not None:
                        # live training data (operator only; 2026-11-10): the frame at 320x180, joined offline with the
                        # oracle's head positions by the call's epoch and the tick
                        import cv2

                        name = f"{call_tag}_{waited:04d}_{now}.jpg"
                        cv2.imwrite(os.path.join(frames_dir, name), cv2.resize(img, (320, 180), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, 90])
                        row["frame"] = name
                    trace.write(json.dumps(row) + "\n")
                    last_hash = fh
            if p_near >= det.threshold and (last_fire is None or now - last_fire >= END_BED_GAP_TICKS):
                lt0 = lt_now()
                note = (await fast()) if fast is not None and os.environ.get("RSG_FAST_REARM", "1") != "0" else None
                if note is None:
                    note = await bomb(False)
                # the gap counts from the blast, not from the re-arm after it (live 2026-11-08 END-61: 3 strikes in a
                # landing, 48-90 ticks apart against the bench's 10-40; the re-arm's ticks were added to every gap)
                lt1 = lt_now()
                if re.search(r"dragon (\d+) -> (\d+) HP", note) and any(int(a) > int(b) for a, b in re.findall(r"dragon (\d+) -> (\d+) HP", note)):
                    self._landing_heard = int(ctx.clock.igt_ticks())  # it took damage: still landing, the next call may strike
                by_clock = ctx.clock.igt_ticks() - now  # the game's own clock: more than the ticker's count means the
                # world ran outside the lockstep steps during the fire and re-arm (2026-11-15: ~5 more a fire, growing)
                rearm = lt1 - lt0 if lt0 is not None and lt1 is not None else by_clock
                last_fire = now
                fired += 1
                notes.append(f"strike {fired} at +{waited} ticks (p {p_near:.2f}; fired and re-armed in {rearm} ticks, {by_clock} by the game's clock): {note}")
                if "it is dying" in note:
                    why = "the dragon's bar is empty"
                    break
                if "no bed left" in note and "next bed waits" not in note:
                    why = "no bed left"
                    break
                await self._probe_look(ctx, mc, LAND_LOOK[0], LAND_LOOK[1])
                det.reset()
                base = (await frozen_snap(mc)).health
                # its own blast is not a hit to answer: the call's damage tally (hurt(): a call decided while hurt stops
                # after RESPONSE_LOSS_LIMIT more) starts again from here (2026-11-15: with the 4-tick re-arm, 4 blasts in
                # 50 ticks, 2 health each, stopped the strike as "still losing health")
                if base is not None:
                    hp["ref"] = base
            s = await frozen_snap(mc)
            if s.health is not None and s.health < 8:
                why = f"health {s.health:g}"
                break
            # anything else that hurts or a shot: the pilot's to dodge, at once (live 2026-11-08 END-56: landing_strike
            # called while the dragon strafed sat 15 health away in the cell before the damage stop)
            if base is not None and s.health is not None and s.health < base - 1.5:
                why = (f"HURT {base:g} -> {s.health:g} (not by a strike: a fireball's cloud or the dragon? sprint 6+ blocks out of "
                       "the cloud now, then come back for the landing)")
                break
            shot = next((ln for ln in heard_lines(s) if str(getattr(ln, "key", "") or "").startswith(DRAGON_SHOOT)), None)
            if shot is not None:
                why = "FIREBALL: 'Dragon shoots': it is strafing, not landing: sprint 8+ blocks sideways now"
                break
            b = await bar()
            if b is not None and b <= 0.0:
                why = "the dragon's bar is empty"
                break
        b = await bar()
        hp["notes"].append(f"landing_strike: {fired} strike(s) in {waited} ticks, ended: {why}; highest P(head near) {best:.2f}"
                           + (f"; dragon {bar0 * 200:.0f} -> {b * 200:.0f} HP" if bar0 is not None and b is not None else "")
                           + (f" | {' | '.join(notes)}" if notes else ""))
        return None

    async def _shelter(self, ctx: SkillContext, mc: Any, window: bool, hp: dict[str, Any], *, roof: bool = True) -> Outcome | None:
        """Wall the player into its own block: each side at feet and head height (the facing side's head cell left open with
        ``window``). No roof: from inside, the top face of a block above the eye cannot be seen to place on. Live 2026-10-17
        rods runs 1-2: under blaze fire, cover built one block per decision came too late (dead at 28 and 57 s IGT); run 3:
        built with motor.place_block (two aims and several reads with the world going per block) it took 227 ticks and the
        player was knocked off the platform before it closed. Now each block is one direct turn onto the support's top
        face, a frozen check, one click and one frozen read (~6 ticks a block), after a crouched step to the cell centre
        (a body over the cell line blocks that side)."""
        s = await frozen_snap(mc)
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "shelter: position or facing unknown")
        hb = list(getattr(s, "hotbar", None) or ())
        idx = next((i for i, r_ in enumerate(hb) if str(getattr(getattr(r_, "stack", None), "item", "") or "") in SHELTER_BLOCKS), None)
        if idx is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "shelter: no cobblestone, netherrack or other stone block in the hotbar")
        item = str(hb[idx].stack.item)
        if hp.get("sneak"):
            hp["sneak"] = False
            await hold_sneak(ctx, False)
        x, z = math.floor(s.position.x), math.floor(s.position.z)
        front = cardinal(s.facing.yaw)
        if front is None:
            front = math.floor(wrap_degrees(s.facing.yaw) / 90.0 + 0.5) * 90.0
        await mc.ensure_running()
        await ctx.body.select_slot(idx)
        # crouched one-tick nudges toward the centre of the cell, each checked by a frozen read (live 2026-10-17 rods
        # run 6: one 3-tick step held through the server's lag carried the player 1.85 blocks into the next cell, and
        # the walls went up around the old one)
        for _ in range(SHELTER_NUDGES):
            ox, oz = s.position.x - x - 0.5, s.position.z - z - 0.5
            if max(abs(ox), abs(oz)) <= SHELTER_CENTRE_TOL:
                break
            yr = math.radians(float(s.facing.yaw))
            fwd = -ox * -math.sin(yr) + -oz * math.cos(yr)  # the offset back to the centre along facing and to the right
            rgt = -ox * -math.cos(yr) + -oz * -math.sin(yr)
            keys = {k: True for k, on in (("forward", fwd > 0.08), ("back", fwd < -0.08), ("right", rgt > 0.08), ("left", rgt < -0.08)) if on}
            if not keys:
                break
            await mc.set_keys(KeyState(sneak=True, **keys))
            await mc.wait(1)
            await mc.set_keys(KeyState(sneak=True))
            await mc.wait(2)
            s2 = await frozen_snap(mc)
            if s2.position is None or s2.facing is None:
                break
            s = s2
        await mc.set_keys(KeyState())
        await mc.wait(1)
        s = await frozen_snap(mc)
        if s.position is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "shelter: position unknown after centring")
        x, z = math.floor(s.position.x), math.floor(s.position.z)  # the cell the player now stands in
        y = math.floor(s.position.y + 1e-6)
        r = math.radians(front)
        fx, fz = round(-math.sin(r)), round(math.cos(r))
        sides = [(fx, fz), (-fx, -fz), (fz, -fx), (-fz, fx)]  # front, back, and the two flanks
        placed, solid, missed = 0, 0, []

        async def put(support: tuple[int, int, int], cell: tuple[int, int, int]) -> None:
            nonlocal placed, solid
            s = await frozen_snap(mc)
            if s.position is None:
                missed.append(f"{cell[0]},{cell[1]},{cell[2]} (no position)")
                return
            tx, ty, tz = support[0] + 0.5, support[1] + 1.0, support[2] + 0.5  # the support's top face, centre
            dx, dy, dz = tx - s.position.x, ty - (s.position.y + EYE), tz - s.position.z
            yaw = math.degrees(math.atan2(-dx, dz))
            pitch = math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
            s = await self._probe_look(ctx, mc, yaw, pitch, s)
            tb = s.targeted_block
            at = None if tb is None else (tb.x, tb.y, tb.z)
            if at == cell:
                solid += 1
                return
            bid = str(getattr(s, "targeted_block_id", "") or "")
            if at != support or not top_face_hit(s, tb) or any(w in bid for w in SHELTER_NO_CLICK):
                missed.append(f"{cell[0]},{cell[1]},{cell[2]} (aimed at {bid or 'nothing'} {at})")
                return
            await mc.ensure_running()
            await ctx.body.use(1)
            await mc.wait(1)
            s2 = await frozen_snap(mc)
            tb2 = s2.targeted_block
            if tb2 is not None and (tb2.x, tb2.y, tb2.z) == cell:
                placed += 1
            else:
                missed.append(f"{cell[0]},{cell[1]},{cell[2]} (not placed: the body over the cell line, or no block)")

        plan: list[tuple[tuple[int, int, int], tuple[int, int, int]]] = []
        for k, (dx, dz) in enumerate(sides):  # the facing side first: it is the one under fire
            cx, cz = x + dx, z + dz
            plan.append(((cx, y - 1, cz), (cx, y, cz)))  # feet level, on the floor beside the player
            if not (k == 0 and window):  # the window: the head cell on the facing side stays open
                plan.append(((cx, y, cz), (cx, y + 1, cz)))  # head level, on the block below it
        # one sweep with no reads: a turn computed from the one read above, a click, the next (live 2026-10-17 rods run
        # 7: with a frozen check and read per block, the world ran ~73 ticks a block between the round trips)
        count0 = shelter_count(s, item)
        cy, cp = float(s.facing.yaw), float(s.facing.pitch)
        await mc.ensure_running()
        await mc.wait(1)  # a turn sent the moment the world resumes can be dropped
        # use held through the sweep: the game repeats a held use every 4 ticks, so each block is one turn and a 4-tick
        # wait (live 2026-10-17 rods run 8: a turn, a wait, a click and a wait per block, each a ~0.2 s round trip with
        # the world going, took ~31 ticks a block)
        # crouched: a crouching player's movement, knockback included, stops at a ledge (live 2026-10-17 rods run 12: a
        # blaze shot during the build knocked the player 5 blocks down off the corridor)
        facts = getattr(mc, "facts", None)
        eye = SNEAK_EYE
        with contextlib.suppress(Exception):
            eye = float(facts.sneak_eye_height()) if facts is not None else SNEAK_EYE
        await mc.set_keys(KeyState(sneak=True))
        await mc.wait(1)  # the eye drops to the crouching height
        yaw, pitch = aim_top_face(s.position, plan[0][0], eye)
        await ctx.body.look(float(wrap_degrees(yaw - cy)), float(pitch - cp), LookMode.REL)
        cy, cp = yaw, pitch
        await mc.wait(SHELTER_TURN_TICKS)
        await mc.set_keys(KeyState(use=True, sneak=True))
        await mc.wait(SHELTER_USE_REPEAT)
        for support, _cell in plan[1:]:
            yaw, pitch = aim_top_face(s.position, support, eye)
            await ctx.body.look(float(wrap_degrees(yaw - cy)), float(pitch - cp), LookMode.REL)
            cy, cp = yaw, pitch
            await mc.wait(SHELTER_USE_REPEAT)
        await mc.set_keys(KeyState())
        s = await frozen_snap(mc)
        count1 = shelter_count(s, item)
        swept = count0 - count1 if count0 is not None and count1 is not None else None
        if swept is None or swept < len(plan):
            for support, cell in plan:  # the checked pass: cells the sweep filled read as already solid
                await put(support, cell)
            s = await frozen_snap(mc)
        roofed = None
        if roof and s.position is not None and s.facing is not None:
            roofed = await self._roof(ctx, mc, s, (x, y, z), (-fx, -fz), item)
            s = await frozen_snap(mc)
        if s.facing is not None:
            await self._probe_look(ctx, mc, front, 0.0, s)  # face the window (or the front wall) at eye level
        if swept is not None:
            solid = max(0, solid - swept)
            placed += swept
        note = f"shelter at {x},{y},{z}: {placed} blocks placed, {solid} already solid" + (f", window toward yaw {front:g}" if window else "")
        if roofed is not None:
            note += "; roof " + roofed
        if missed:
            note += "; not placed: " + "; ".join(missed[:4])
        if not window and (missed or (roof and roofed is not None and not roofed.startswith("built"))):
            # a closed box asked for and not closed: the rest of the call (a wait, eating) must not run in it (live
            # 2026-11-07 END-36: one wall not placed, the wait ran on, a fireball burst through the gap and its cloud
            # filled the box, 13 -> 7 -> 1 -> dead)
            return Outcome.failed(ctx.call, "direct.shelter_open", note + ": NOT CLOSED: an open side or top lets the dragon "
                                  "see you and a cloud in: close it (place a block in the gap) or get out; do not wait in it")
        hp["notes"].append(note)
        return None

    async def _roof(self, ctx: SkillContext, mc: Any, s: Any, cell: tuple[int, int, int], back: tuple[int, int], item: str) -> str:
        """A block over the head: (1) jump with use held, aimed at the top face of the back wall's head block, which the
        eye can see near the top of the jump: a third block goes on it; (2) standing, look up at that block's inner face
        and click: the block goes into the cell above the head. Live 2026-10-17 rods runs 9 and 13: blazes hovering over
        the open top shot down into the cell ("open roof lets them shoot in")."""
        x, y, z = cell
        bx, bz = x + back[0], z + back[1]
        count0 = shelter_count(s, item)
        cy, cp = float(s.facing.yaw), float(s.facing.pitch)
        await mc.set_keys(KeyState())
        await mc.wait(1)
        yaw, pitch = aim_top_face(s.position, (bx, y + 1, bz), EYE + ROOF_JUMP_EYE)
        await ctx.body.look(float(wrap_degrees(yaw - cy)), float(pitch - cp), LookMode.REL)
        cy, cp = yaw, pitch
        await mc.wait(SHELTER_TURN_TICKS)
        await mc.set_keys(KeyState(jump=True, use=True))
        await mc.wait(ROOF_JUMP_TICKS)
        await mc.set_keys(KeyState())
        await mc.wait(ROOF_LAND_TICKS)
        s1 = await frozen_snap(mc)
        if s1.position is None:
            return "not built (position unknown)"
        # the inner face of the new block: on the cell line toward the back, half a block up from its bottom
        tx, ty, tz = x + 0.5 + back[0] * 0.5, y + 2.5, z + 0.5 + back[1] * 0.5
        dx, dy, dz = tx - s1.position.x, ty - (s1.position.y + EYE), tz - s1.position.z
        yaw, pitch = math.degrees(math.atan2(-dx, dz)), math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
        s1 = await self._probe_look(ctx, mc, yaw, pitch, s1)
        tb = s1.targeted_block
        if tb is None or (tb.x, tb.y, tb.z) != (bx, y + 2, bz):
            await mc.set_keys(KeyState())
            return f"not built (no third block on the back wall to build from: the crosshair is on {getattr(s1, 'targeted_block_id', None)})"
        await mc.ensure_running()
        await ctx.body.use(1)
        await mc.wait(1)
        # checked by looking straight up, one more click if it is not there (live 2026-11-07 END-26: "roof uncertain", the
        # top was open, the dragon shot into the box and its cloud killed the player walled in at the bottom)
        for attempt in range(2):
            s2 = await self._probe_look(ctx, mc, yaw, -90.0)
            tb2 = s2.targeted_block
            if tb2 is not None and (tb2.x, tb2.y, tb2.z) == (x, y + 2, z):
                return "built (checked overhead)"
            if attempt:
                break
            s1 = await self._probe_look(ctx, mc, yaw, pitch)
            tb = s1.targeted_block
            if tb is None or (tb.x, tb.y, tb.z) != (bx, y + 2, bz):
                break
            await mc.ensure_running()
            await ctx.body.use(1)
            await mc.wait(1)
        count1 = shelter_count(await frozen_snap(mc), item)
        used = count0 - count1 if count0 is not None and count1 is not None else None
        return (f"NOT BUILT ({used} blocks used): the top is open, nothing over your head: whatever is above can see and "
                "shoot into the box, and a cloud in a box kills: get out, or place the roof yourself")

    async def _lava_check(self, ctx: SkillContext, mc: Any, detail: str) -> tuple[int, int, int] | None:
        """Point the crosshair at a frame lava reading ("lava at x,y,z ...") and let F3 say what is there. The cell when
        F3 names something else (a block or plant, no lava fluid); None when it names lava or nothing could be read. The
        view goes back where it was. Live 2026-10-17 pearls runs 10-11: orange-tipped warped fungus read as lava at
        0.4 blocks stopped every move at 0 ticks."""
        m = re.match(r"lava at (-?\d+),(-?\d+),(-?\d+)", detail)
        if m is None:
            return None
        cx, cy, cz = (int(v) for v in m.groups())
        s = await frozen_snap(mc)
        if s.position is None or s.facing is None:
            return None
        y0, p0 = float(s.facing.yaw), float(s.facing.pitch)
        dx, dy, dz = cx + 0.5 - s.position.x, cy + 0.5 - (s.position.y + EYE), cz + 0.5 - s.position.z
        yaw, pitch = math.degrees(math.atan2(-dx, dz)), math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
        s = await self._probe_look(ctx, mc, yaw, pitch, s)
        verdict = None
        with contextlib.suppress(Exception):
            fl = fluid_of(s)
            tb = s.targeted_block
            if (fl is None or "lava" not in str(fl[1])) and tb is not None and math.dist((tb.x, tb.y, tb.z), (cx, cy, cz)) <= 1.5:
                verdict = (cx, cy, cz)
        await self._probe_look(ctx, mc, y0, p0, s)
        return verdict

    async def _shield_hold(self, ctx: SkillContext, mc: Any, ticks: int, hp: dict[str, Any]) -> bool:
        """A raised offhand shield as a plain key hold of exactly ``ticks`` (False: not a shield hold, use the item). With
        an axe, a sword, a pickaxe or an empty hand, use falls to the offhand. Live 2026-10-17 rods run 7: through
        motor.use_item, whose reads ran with the world going, "use ticks=40" overran a 160-tick budget and the shield
        came down under three blazes (17 -> 10)."""
        s = await frozen_snap(mc)
        off = getattr(s, "offhand", None)
        if off is None or getattr(off, "stack", None) is None or off.stack.item != "minecraft:shield":
            return False
        held = None
        with contextlib.suppress(Exception):
            held = s.held_item()
        if held is not None and not any(fnmatch.fnmatchcase(held, g) for g in SHIELD_HANDS):
            return False
        bid = str(getattr(s, "targeted_block_id", "") or "")
        if held is not None and held.endswith("_axe") and any(w in bid for w in ("log", "stem", "wood", "hyphae")):
            return False  # the axe would strip the block it points at
        await mc.set_keys(KeyState(use=True))
        await mc.wait(ticks)
        await mc.set_keys(KeyState())
        hp["notes"].append(f"shield raised {ticks} ticks")
        return True

    async def _hit(self, ctx: SkillContext, mc: Any, n: int, gap: int, hp: dict[str, Any], p: Any) -> Outcome | None:
        """n separate attack clicks at the crosshair, ``gap`` ticks apart: in 1.16 a held attack button hits a mob once, and a
        hit before the weapon's cooldown does little damage. Stops (keys released) when the player is hurt, as a move does.
        A click is made only while F3 names an entity under the crosshair ("Targeted Entity": what a click hits, within the
        3-block reach), when F3 is read; otherwise it would hit the ground (live 2026-10-20 RSG-7: clicks at the grass)."""
        done = skipped = 0
        guard = False
        with contextlib.suppress(Exception):
            s0 = await mc.snap_motor()
            off = s0.offhand
            guard = off is not None and off.stack is not None and off.stack.item == "minecraft:shield"
        from .fight import plant_in_way

        plants = 0
        for i in range(n):
            sb = await mc.snap_motor()
            if getattr(sb, "f3", None) is not None and getattr(sb, "targeted_entity", None) is None and plant_in_way(sb) is not None:
                # a plant in front of the mob catches the click (live 2026-10-23 FULL_rsg_village: two hits at a cow refused,
                # the crosshair on tall grass): one click breaks it, then read again
                await mc.set_keys(KeyState(attack=True))
                await mc.wait(1)
                await mc.set_keys(KeyState())
                plants += 1
                sb = await mc.snap_motor()
            if getattr(sb, "f3", None) is not None and getattr(sb, "targeted_entity", None) is None:
                skipped += 1
            else:
                await mc.set_keys(KeyState(attack=True))
                await mc.wait(1)
                await mc.set_keys(KeyState())
                done += 1
            stop = await poll_aborts(ctx)
            if stop is not None:
                return stop
            s = await mc.snap_motor()
            out = await hurt(ctx, mc, s, hp, "hit", stop=p.damage_stop)
            if out is not None:
                return Outcome.failed(ctx.call, out.reason, f"{out.detail} (after {done} of {n} hits)")
            if i < n - 1:
                if guard and gap >= 10:
                    # the shield up between clicks (blocks fire charges and melee from the front after 5 ticks); a
                    # player using an item cannot attack, so it comes down 2 ticks before the next click
                    await mc.set_keys(KeyState(use=True))
                    await mc.wait(gap - 3)
                    await mc.set_keys(KeyState())
                    await mc.wait(2)
                else:
                    await mc.wait(max(1, gap - 1))
        hp["notes"].append(f"hit: {done} clicks, {gap} ticks apart" + (", shield up between them" if guard and gap >= 10 and n > 1 else "")
                           + (f"; {plants} plant(s) in the way broken first" if plants else "")
                           + (f"; {skipped} not clicked: F3 showed no entity under the crosshair (aim at the mob, within 3 blocks)" if skipped else ""))
        return None

    async def _guarded(self, ctx: SkillContext, mc: Any, coro: Any, hp: dict[str, Any], what: str) -> Outcome:
        """A compound dig run under :func:`guarded`."""
        return await guarded(ctx, mc, coro, hp, what)

    async def _stairs(self, ctx: SkillContext, mc: Any, dy: int, hp: dict[str, Any]) -> Outcome | None:
        """``motor.staircase_up`` / ``motor.staircase_down`` to the feet level + dy toward the cardinal the player faces,
        standing, with the best hotbar pickaxe. Live 2026-10-16 runs 6-8: walled into a netherrack mass, Fable climbed out
        by hand (mine two blocks up, pillar) at ~2 blocks per decision, three times."""
        if dy == 0:
            return None
        s = await mc.snap_motor()
        if s.position is None or s.facing is None:
            return Outcome.failed(ctx.call, "motor.f3_unreadable", "stairs: position or facing unknown")
        travel = cardinal(s.facing.yaw)
        if travel is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", f"stairs: your yaw {s.facing.yaw:.0f} is between two of N/E/S/W; look_at bearing 0, 90, 180 or -90 first")
        heading = {0.0: "south", 90.0: "west", 180.0: "north", -90.0: "east"}[travel]
        if hp.get("sneak"):
            hp["sneak"] = False
            await hold_sneak(ctx, False)
        y0 = math.floor(s.position.y + 1e-6)
        t0 = ctx.clock.igt_ticks()
        skill = "motor.staircase_up" if dy > 0 else "motor.staircase_down"
        broke: list[str] = []  # pickaxes worn out on the way: go on with the next one, else by hand (hand_or_pickaxe)
        while True:
            tool = await hand_or_pickaxe(ctx, mc, s)
            out = await self._guarded(ctx, mc, delegate(ctx, self.registry, skill, {"target_y": max(1, min(255, y0 + dy)), "heading": heading, "allow_outside_ring": True, **({"tool": tool} if tool else {})}), hp, "stairs")
            if out.reason == "direct.damaged":
                return out
            s = await mc.snap_motor()
            if not (out.reason == "motor.item_missing" and tool and len(broke) < HAND_CUT_TRIES and s.position is not None
                    and dig_pickaxe(getattr(s, "hotbar", None)) != tool):
                break
            broke.append(tool.removeprefix("minecraft:"))
        where = f" at {s.position.x:.1f} {s.position.y:.1f} {s.position.z:.1f}" if s.position is not None else ""
        got = f"{math.floor(s.position.y + 1e-6) - y0:+d}" if s.position is not None else "?"
        took = f"{(ctx.clock.igt_ticks() - t0) / 20:.0f} s"
        if broke:
            took += f"; {' and '.join(broke)} broke, went on with {dig_pickaxe(getattr(s, 'hotbar', None)) or 'the hand'}"
        if out.status is OutcomeStatus.SUCCEEDED:
            hp["notes"].append(f"stairs: {got} blocks ({heading}), now{where}, standing ({took})")
            return None
        return Outcome.failed(ctx.call, out.reason, f"stairs {heading}: stopped at {got} of {dy:+d} blocks, now{where} ({took}): {out.detail or out.reason}")

    async def _retrace(self, ctx: SkillContext, mc: Any, n: int, p: PrimsParams, hp: dict[str, Any]) -> Outcome | None:
        """``retrace n``: walk back about n blocks along the spatial memory's trail of positions (rsg/worldmodel/spatial.py),
        newest first: face each point (absolute, whatever the view was), walk to it, jumping where it is higher. No
        look-ahead and no damage stop: it is the way out, over ground the player stood on. Live 2026-10-19 RSG-2: in lava
        at the foot of its own staircase, "move back,jump" was relative to a view just turned for the water bucket and
        walked deeper in (13 -> 4 -> dead). It walks crouched unless it is an escape decided while being hurt
        (``damage_stop`` False): a crouched player never walks off an edge, so ground mined or opened since the trail was
        laid stops it (BLOCKED) instead of dropping it (live 2026-10-23 RSG-9-r13: retrace n=32 across a basalt delta walked
        into a 20-block shaft its own stairs had opened, onto magma, 20 -> 1, dead)."""
        from rsg.worldmodel.spatial import EXTRAS_KEY

        mem = (getattr(ctx, "extras", None) or {}).get(EXTRAS_KEY)
        s = await mc.snap_motor()
        if mem is None or s.position is None:
            return Outcome.failed(ctx.call, "direct.primitive_error", "retrace: no trail to follow (no position memory, or the position is unread)")
        g = mem.grid(None)
        seg0 = g.breaks[-1] if g.breaks else 0
        base, floor = retrace_base(list(g.trail), seg0, s.position, self.__dict__.get("_retrace_chain"))
        pts = retrace_waypoints(base, s.position, float(n))
        if not pts:
            return Outcome.failed(ctx.call, "direct.primitive_error", "retrace: no point of the trail lies behind you (it restarts after a death or a teleport)")
        start, reached = s.position, 0
        for x, y, z in pts:
            for _ in range(RETRACE_TRIES):
                s = await mc.snap_motor()
                pos = s.position
                if pos is None or (math.hypot(x - pos.x, z - pos.z) < RETRACE_NEAR and abs(y - pos.y) < 1.2):
                    break
                d = math.hypot(x - pos.x, z - pos.z)
                out = await self._one(ctx, mc, PrimAction(do="look_abs", yaw=math.degrees(math.atan2(-(x - pos.x), z - pos.z)), pitch=RETRACE_PITCH), p, hp)
                if out is not None:
                    return out
                up = y > pos.y + 0.4
                crouch = bool(hp.get("sneak")) or p.damage_stop
                if (up or not crouch) and not in_water_now(s):
                    # a jump beats the crouch's edge clamp, and a standing walk has none: look at the ground first (live
                    # 2026-11-11 i2 r19: a tunnel had just opened the floor beside the player; retrace jumped toward the
                    # next point, up its own stairs, into the opening and fell 20 blocks into the lava sea with the 2-rod
                    # kit). Walls and steps pass (a rise is what the jump is for); a drop or lava stops it before the step
                    yaw_pt = math.degrees(math.atan2(-(x - pos.x), z - pos.z))
                    why, _pitch, _seen, _step = await self._ground_ahead(ctx, mc, RETRACE_PITCH, yaw_pt)
                    out = await self._one(ctx, mc, PrimAction(do="look_abs", yaw=yaw_pt, pitch=RETRACE_PITCH), p, hp)
                    if out is not None:
                        return out
                    if why is not None and why.startswith(("DROP", "LAVA", "VINES")):
                        now = pos
                        self._retrace_chain = (seg0, floor, (float(now.x), float(now.y), float(now.z)))
                        hp["notes"].append(f"retrace: STOPPED at {now.x:.1f} {now.y:.1f} {now.z:.1f} after {reached} of {len(pts)} trail points, "
                                           f"before the step toward {x:.1f} {y:.0f} {z:.1f}: {why.split('. ')[0]} (the ground the trail crossed "
                                           "is gone: dug or opened since). Look before going on")
                        return None
                cap, speed = (60, RETRACE_CROUCH_SPEED) if crouch else (30, RETRACE_SPEED)
                await mc.move(KeyState(forward=True, jump=up, sneak=crouch), max(3, min(cap, int(d / speed) + (4 if up else 0))))
                stop = await poll_aborts(ctx)
                if stop is not None:
                    return stop
                if up:
                    await land(mc)
                s2 = await mc.snap_motor()
                if s2.position is not None and s2.position.y < min(pos.y, y) - RETRACE_DROP:
                    # the step ended lower than it began and than its trail point: the ground the trail crossed is gone
                    # (live 2026-10-30 EC2 i2: its stairs had dug away the floor under its older tunnel; each jump toward
                    # a tunnel point, which beats the crouch's edge clamp, landed a step lower, down the stairs and off
                    # their foot into an opening: 59 blocks into the lava sea, dead)
                    await mc.release()
                    now = s2.position
                    self._retrace_chain = (seg0, floor, (float(now.x), float(now.y), float(now.z)))
                    hp["notes"].append(f"retrace: STOPPED at {now.x:.1f} {now.y:.1f} {now.z:.1f} after {reached} of {len(pts)} trail points: "
                                       f"the step toward {x:.1f} {y:.0f} {z:.1f} dropped you to Y {now.y:.1f}, below where it began (Y "
                                       f"{pos.y:.1f}) and below the trail: the ground the trail crossed there is gone (dug or opened "
                                       "since). Look before going on")
                    return None
            else:
                s = await mc.snap_motor()
                if s.position is not None and math.hypot(x - s.position.x, z - s.position.z) >= RETRACE_NEAR:
                    break  # blocked: no progress to this point in RETRACE_TRIES walks
            reached += 1
        prev_y = None
        for _ in range(12):  # land first: the last walk may end in a jump
            s = await mc.snap_motor()
            y = s.position.y if s.position is not None else None
            if y is not None and prev_y is not None and abs(y - prev_y) < 1e-3:
                break
            prev_y = y
            await mc.wait(2)
        now = s.position
        self._retrace_chain = (seg0, floor, (float(now.x), float(now.y), float(now.z))) if now is not None else None
        back = math.dist((start.x, start.y, start.z), (now.x, now.y, now.z)) if now is not None else 0.0
        where = f", now at {now.x:.1f} {now.y:.1f} {now.z:.1f}" if now is not None else ""
        blocked = "" if reached == len(pts) else f"; BLOCKED at point {reached + 1} of {len(pts)} (the way back is not walkable from here: look before going on)"
        hp["notes"].append(f"retrace: {reached} of {len(pts)} trail points, {back:.1f} blocks from where it began{where}{blocked}")
        return None

    def warm_fight(self) -> None:
        """Start loading the fight tracker in the background (SAM 2's first look on MPS takes seconds to minutes)."""
        if self.__dict__.get("_fight_warm") is None:
            import asyncio
            from .fight import warm_in_background

            self.__dict__["_fight_warm"] = warm_in_background(fight_tracker(self), asyncio.get_running_loop())

    async def _fight(self, ctx: SkillContext, mc: Any, a: PrimAction, p: PrimsParams, hp: dict[str, Any]) -> Outcome | None:
        """``fight`` (rsg/commander/fight.py): look at the target, then the per-tick loop; its summary is the note."""
        from .fight import SamTracker, run_fight

        if a.yaw is not None:
            out = await self._one(ctx, mc, PrimAction(do="look_abs", yaw=a.yaw, pitch=a.pitch), p, hp)
            if out is not None:
                return out
        tracker = fight_tracker(self)
        not_lava = self.__dict__.setdefault("_not_lava", set())

        def gate(keys: tuple[str, ...], mob_dist: float | None = None) -> str | None:
            s = mc.last
            if s is None or not p.hazard_gate:
                return None
            blk = hazard_block(s, mc, keys, 4, p.drop_limit, not_lava=not_lava)
            if blk is None:
                return None
            if blk[0] in ("direct.lava_ahead", "direct.fire_ahead") and mob_dist is not None:
                m = re.search(r"within ([\d.]+) blocks", blk[1])
                if m is not None and abs(float(m.group(1)) - mob_dist) < 1.5:
                    return None  # the mob's red hurt flash reads as lava in the frame (live 2026-10-18 skeleton bench)
            return f"{blk[0]}: {blk[1]}"

        box = (a.box_w, a.box_h) if a.box_w and a.box_h else None
        log = await run_fight(mc, ctx.body, tracker, cap=int(a.ticks or 200), style=a.style or "shield", flee_hp=6 if a.flee_hp is None else int(a.flee_hp), gate=gate, start_box=box,
                              mob=a.mob)
        hp["notes"].append(log.text())
        if log.end.startswith("no frame"):
            return Outcome.failed(ctx.call, "direct.primitive_error", log.text())
        return None

    async def _one(self, ctx: SkillContext, mc: Any, a: PrimAction, p: PrimsParams, hp: dict[str, Any]) -> Outcome | None:
        body = ctx.body
        if a.do in ("look", "look_abs"):
            s = await mc.snap_motor()
            fac = s.facing
            if a.do == "look_abs":
                yaw = a.yaw if a.yaw is not None else (fac.yaw if fac is not None else None)
                pitch = a.pitch if a.pitch is not None else (fac.pitch if fac is not None else 0.0)
                if yaw is None:
                    return Outcome.failed(ctx.call, "direct.primitive_error", "look_at without an F3 facing to keep")
            elif fac is not None:
                yaw, pitch = wrap_degrees(fac.yaw + (a.dyaw or 0.0)), max(-90.0, min(90.0, fac.pitch + (a.dpitch or 0.0)))
            else:
                await mc.ensure_running()
                await body.look(float(a.dyaw or 0.0), float(a.dpitch or 0.0), LookMode.REL)  # no F3 facing: open-loop turn
                return None
            safe = end_pitch(float(pitch), s.dimension)
            if safe != pitch and isinstance(hp.get("notes"), list):
                hp["notes"].append(f"END: pitch {pitch:.0f} is level enough to meet an enderman's eyes: looking {safe:.0f} down instead "
                                   f"(the horizon stays in the top of the frame; look up past -{END_LOOK_BAND:.0f} for the dragon in the air)")
            pitch = safe
            out = await delegate(ctx, self.registry, "motor.look_to", {"yaw": float(yaw), "pitch": float(pitch), "tol_deg": 1.0})
            return None if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) else out
        if a.do == "sneak":
            if not a.on and (hp.get("sneak") or bool(getattr(mc, "sneak_held", False))):
                # the response to being hurt in the End may stand up over a drop it can take: a short fall leaves a cloud's
                # disk (live 2026-11-07 END-18: refused on a rim in a cloud, 10 -> 5 -> dead)
                escape = not p.damage_stop and (await frozen_snap(mc)).dimension is Dimension.END
                why = await self._edge_under(ctx, mc, END_ESCAPE_DROP if escape else PROBE_DROP)
                if why is not None:
                    return Outcome.failed(ctx.call, "direct.primitive_error", f"sneak on=false refused: {why}")
            hp["sneak"] = bool(a.on)
            await hold_sneak(ctx, bool(a.on))
            return None
        if a.do == "pillar":
            return await self._pillar(ctx, mc, int(a.n or 1))
        if a.do == "bridge":
            return await self._bridge(ctx, mc, int(a.n or 1), hp)
        if a.do == "tunnel":
            return await self._tunnel(ctx, mc, int(a.n or 1), hp)
        if a.do == "stairs":
            return await self._stairs(ctx, mc, int(a.dy or 0), hp)
        if a.do == "retrace":
            return await self._retrace(ctx, mc, int(a.n or 4), p, hp)
        if a.do == "hit":
            return await self._hit(ctx, mc, int(a.n or 3), int(a.gap or 25), hp, p)
        if a.do == "fight":
            return await self._fight(ctx, mc, a, p, hp)
        if a.do == "shelter":
            return await self._shelter(ctx, mc, a.window is not False, hp, roof=a.roof is not False)
        if a.do == "seal":
            return await self._seal(ctx, mc, hp)
        if a.do == "bed_setup":
            return await self._bed_setup(ctx, mc, hp)
        if a.do == "bed_bomb":
            return await self._bed_bomb(ctx, mc, int(a.n or 4), hp, slots=a.slots)
        if a.do == "landing_setup":
            return await self._landing_setup(ctx, mc, hp)
        if a.do == "landing_bomb":
            return await self._landing_bomb(ctx, mc, int(a.n or 1), hp, slots=a.slots, arm_only=bool(a.on))
        if a.do == "landing_strike":
            return await self._landing_strike(ctx, mc, int(a.ticks or 400), hp, slots=a.slots)
        if a.do == "wait_perch":
            return await self._wait_perch(ctx, mc, int(a.ticks or 600), hp)
        if a.do == "breath_check":
            return await self._breath_check(ctx, mc, hp)
        if a.do == "goto_cell":
            return await self._goto_cell(ctx, mc, int(a.x or 0), int(a.z or 0), p, hp)
        if a.do == "run_in":
            return await self._run_in(ctx, mc, p, hp, to=(int(a.x), int(a.z)) if a.x is not None and a.z is not None else None)
        if a.do == "end_route":
            return await self._end_route(ctx, mc, p, hp, to=(int(a.x), int(a.z)) if a.x is not None and a.z is not None else END_ROUTE_TO)
        if a.do == "pearl_in":
            return await self._pearl_in(ctx, mc, p, hp)
        if a.do == "pearl_down":
            return await self._pearl_down(ctx, mc, hp)
        if a.do == "swap_hands":
            await mc.ensure_running()
            r = await body.swap_offhand()
            return None if r.ok else Outcome.failed(ctx.call, r.reason or "direct.swap_failed", r.detail or "")
        if a.do == "wait_ticks" and not (hp.get("sneak") or ctx.clock.paused):
            with contextlib.suppress(Exception):
                if (await mc.snap_motor()).dimension is Dimension.END:
                    # in the End every wait comes back on a fireball, the perch growl or a hit (live 2026-10-30 END-5: a
                    # wait_ticks 400 near the fountain, after dodging one fireball, sat through the next: 20 -> 14, then dead)
                    return await self._wait_perch(ctx, mc, int(a.ticks or 1), hp)
        if a.do in TIMED:
            crouched = a.do == "move" and ("sneak" in a.keys or bool(hp.get("sneak")))
            keys = KeyState(**{k: True for k in a.keys}, **({"sneak": True} if crouched and "sneak" not in a.keys else {})) if a.do == "move" else KeyState(attack=True) if a.do == "attack" else KeyState()
            want = int(a.ticks or 1)
            gated = p.hazard_gate and not getattr(mc, "no_safety", False)
            dodge = False  # (set for moves below; the chunk loop serves attacks and waits too)
            hp["in_lava"] = False
            if a.do == "move":
                # a move made IN lava is the way out of it (live 2026-10-30 EC2 i2: fallen into the Nether's lava sea, four
                # moves toward land were refused "LAVA AHEAD" or stopped by the burn, 17 -> dead): no lava gate, no
                # look-ahead, no damage stop. The lava-contact reflex (back out the way you came) would also walk it back
                # into the pool it is leaving (live 2026-10-29 EC2 i1, on its stairs)
                with contextlib.suppress(Exception):
                    from rsg.motor.hazards import lava_evidence

                    s0 = await mc.snap_motor()
                    if in_lava_now(s0, lava_evidence(mc, s0)[0]):
                        hp["lava_escaped"] = True
                        hp["in_lava"] = True
                        hp["notes"].append("in lava: swims on the way you face, no look-ahead, not stopped by the burn (already standing in lava)")
            if a.do == "move" and gated and not hp["in_lava"]:
                s = await mc.snap_motor()
                not_lava: set[tuple[int, int, int]] = self.__dict__.setdefault("_not_lava", set())  # kept across calls
                blk = hazard_block(s, mc, a.keys, min(want, p.chunk_ticks), p.drop_limit, not_lava=not_lava, ahead_only=not p.damage_stop)
                for _ in range(LAVA_CHECKS):
                    if blk is None or blk[0] != "direct.lava_ahead":
                        break
                    cell = await self._lava_check(ctx, mc, blk[1])
                    if cell is None:
                        break  # F3 saw lava there, or could not tell: the gate stands
                    if len(not_lava) > 256:
                        not_lava.clear()
                    not_lava.add(cell)
                    hp["notes"].append(f"frame lava at {cell[0]},{cell[1]},{cell[2]} is not lava (F3 looked): ignored")
                    s = await frozen_snap(mc)
                    blk = hazard_block(s, mc, a.keys, min(want, p.chunk_ticks), p.drop_limit, not_lava=not_lava, ahead_only=not p.damage_stop)
                if blk is not None:
                    return Outcome.failed(ctx.call, blk[0], blk[1])
            held = 0
            p0 = None
            if crouched:
                with contextlib.suppress(Exception):
                    p0 = (await mc.snap_motor()).position
            if a.do == "move":
                # exact: the keys are down for exactly the ticks asked and let go before every read (live 2026-10-15: a
                # perception read takes ~0.6 s, sometimes 2; held through the reads, "ticks=16" crouched ran ~50 ticks
                # and a 12-tick walk covered 6.6 blocks, so the model stopped trusting moves and stepped 0.8 block
                # at a time). Ungated, a move up to MOVE_SEGMENT_TICKS is one press; longer ones pause to read.
                # a raised shield stays up through the reads: it blocks only after 5 ticks held, and the probe pauses
                # every few ticks (live 2026-10-17 rods runs 2-3: "walking with the shield up" let go of use at each
                # read, the shield never blocked, and blazes took 20 -> 6)
                shield = "use" in a.keys
                brake = KeyState(sneak=True, use=shield) if crouched else KeyState(use=shield)
                # forward+jump too: live 2026-10-16 run 3 jumped forward off a shelf edge (37 blocks). Backwards and sideways
                # too, looking the way the keys go and turning back before they go down (live 2026-10-29 EC2 i2: the forward
                # look stopped at a ledge, the pilot backed off it with keys=back since "backward moves aren't checked", and
                # fell from y 110 into the lava sea: rods, pearl and kit lost)
                swim = False
                with contextlib.suppress(Exception):
                    swim = in_water_now(await mc.snap_motor())
                if swim:
                    hp["notes"].append("in water: swims on with no drop look-ahead (water breaks a fall)")
                probe = not crouched and not hp["in_lava"] and not swim and any(k in a.keys for k in ("forward", "back", "left", "right")) and want >= PROBE_MIN_TICKS
                face_yaw = probe_yaw = None
                self._probe_drop = PROBE_DROP
                hp["end_escape"] = bool(hp["in_lava"])  # swimming out of lava runs on through the burn
                # an escape in the End: a short fall beats the breath. Decided while hurt, or a dodge soon after a fireball
                # was heard (live 2026-10-30 END-12: two sideways dodges stopped at drops, then 20 -> 14 -> 6 -> dead)
                fired = self.__dict__.get("_fireball_tick")
                dodge = fired is not None and 0 <= ctx.clock.igt_ticks() - fired <= FIREBALL_DODGE_TICKS
                fountain = False  # an End escape by the fountain walks without the gap look-ahead
                if not p.damage_stop or dodge or hp.get("run_in"):  # run_in: a committed sprint into the pit
                    with contextlib.suppress(Exception):
                        sm = await mc.snap_motor()
                        if sm.dimension is Dimension.END:
                            if probe:
                                self._probe_drop = END_ESCAPE_DROP
                                # no void within FOUNTAIN_ZONE of the pillar (the pit is one deep, the bed craters 2-3), and a
                                # look-ahead misread there costs the breath's 6 a second (live 2026-11-07 END-19: in the cloud
                                # at 10 health, a sprint east over flat end stone stopped "DROP AHEAD" after 0 ticks, 10 -> 5
                                # -> dead; END-14 the same by the ring). Walls still stop it (BLOCKED)
                                fountain = near_fountain(sm.position, self.__dict__.get("_end_y0"))
                            # and it runs on while the cloud still hurts, crouched or not: one breath tick is 6, the
                            # response-loss limit (live 2026-10-30 END-14: the escape stopped after 1.3 blocks, 14 -> 8;
                            # 2026-11-07 END-18: a crouched escape, not probed, stopped after 0.7 blocks, 16 -> 10 -> dead)
                            hp["end_escape"] = True
                if probe and not ("forward" in a.keys and not any(k in a.keys for k in ("back", "left", "right"))):
                    with contextlib.suppress(Exception):
                        fac0 = (await mc.snap_motor()).facing
                        face_yaw = float(fac0.yaw)
                        probe_yaw = heading_of(face_yaw, a.keys)
                    probe = probe_yaw is not None  # forward+back cancel: nothing to look along
                seg_cap = p.chunk_ticks if gated else MOVE_SEGMENT_TICKS
                if probe:
                    seg_cap = min(seg_cap, PROBE_SEG_SPRINT if "sprint" in a.keys else PROBE_SEG_WALK)
                pitch0 = None
                speed = 0.36 if ("sprint" in a.keys and "jump" in a.keys) else 0.29 if "sprint" in a.keys else 0.23  # blocks / tick
                last_pos = None
                if probe:
                    with contextlib.suppress(Exception):
                        last_pos = (await mc.snap_motor()).position
                while held < want:
                    seg = min(seg_cap, want - held)
                    step = False
                    # blind only for an escape's first ESCAPE_BLIND_TICKS and while still inside the zone, judged from where
                    # the feet are now (live 2026-11-07 END-23: judged once at the start, a 130-tick escape sprint from 36
                    # out ran blind past the towers, off the island's edge, and fell from y 58 to 30, dead)
                    blind = fountain and held < ESCAPE_BLIND_TICKS and near_fountain(last_pos, self.__dict__.get("_end_y0"))
                    if probe and not blind:
                        if held and "jump" in a.keys:
                            await land(mc)  # the look-ahead measures from the feet: never from the top of a jump
                        # the look under the feet before the first step; not on an escape decided while hurt (its ticks
                        # burn in lava)
                        stop_why, pitch0, seen, step = await self._ground_ahead(ctx, mc, pitch0, probe_yaw, under=held == 0 and p.damage_stop)
                        if face_yaw is not None:
                            await self._probe_look(ctx, mc, face_yaw, pitch0 if pitch0 is not None else 0.0)  # face as asked again
                            if stop_why is not None:
                                stop_why += f" (looked the way keys={','.join(a.keys)} goes, yaw {probe_yaw:.0f})"
                        m = LAVA_AT.match(stop_why or "")
                        if m is not None and not p.damage_stop and in_lava_now(await frozen_snap(mc), [SimpleNamespace(x=int(m[1]) + 0.5, y=int(m[2]) + 0.5, z=int(m[3]) + 0.5)]):
                            # an escape decided while burning, from a cell that is itself lava: the way out may run through
                            # flowing lava, and standing still in it is worse (live 2026-10-29 EC2 i1: in a lava flow on its
                            # own stairs, the move up them was refused "LAVA AHEAD" for the cell at its feet, 7 -> dead)
                            hp["notes"].append(f"{stop_why}: walked on, already standing in lava")
                            stop_why = None
                        if stop_why is not None:
                            hp["notes"].append(f"{stop_why}: stopped after {held} of {want} ticks; look at it before moving on")
                            break
                        # a hit during the look-ahead's turns ends the move before it walks on (live 2026-10-17 pearls run
                        # 9: one 60-tick walk took 20 -> 3 from an enderman, its look-ahead turns running the world)
                        with contextlib.suppress(Exception):
                            out = await hurt(ctx, mc, await frozen_snap(mc), hp, a.do, stop=p.damage_stop and not hp.get("end_escape"))
                            if out is not None:
                                return out
                        # only as far as the ground the ray verified (a rise close ahead hides what lies behind it;
                        # live 2026-10-16 run 4: a sprint-jump crossed a rise and the cliff behind it, 22 blocks)
                        if seen is not None:
                            seg = max(3, min(seg, int((seen - PROBE_MARGIN) / speed)))
                        with contextlib.suppress(Exception):
                            sb = await mc.snap_motor()
                            if sb.facing is not None:
                                fire = burning_ahead(sb, mc, float(sb.facing.yaw) if probe_yaw is None else probe_yaw, seg * speed + 1.5, seen, self.__dict__.get("_not_lava", ()), ahead_only=not p.damage_stop)
                                if fire is not None:
                                    hp["notes"].append(f"FIRE / LAVA AHEAD (seen in the frame): {fire}: stopped after {held} of {want} ticks; go around it "
                                                       "(if it is not fire or lava, a move under 10 ticks is not checked)")
                                    break
                    # a blind escape holds jump too: with no look-ahead nothing sees a one-block step, and a plain sprint
                    # stops at it (live 2026-11-07 END-28: in a cloud at 10 health, a 15-tick sprint met a step, did not
                    # move, 10 -> 4 -> dead)
                    await mc.set_keys(keys.model_copy(update={"jump": True}) if (step or blind) and not crouched else keys)
                    await mc.wait(seg)
                    await mc.set_keys(brake)
                    held += seg
                    notes = hp.get("notes")
                    if step and not crouched and isinstance(notes, list) and STEP_NOTE not in notes:
                        notes.append(STEP_NOTE)
                    hp["held"] = held
                    stop = await poll_aborts(ctx)
                    if stop is not None:
                        return stop
                    s = await mc.snap_motor()
                    # a new hit ends a move and hands back, also with no safety: walking on while hit leaves the model no turn (live
                    # 2026-10-16 run 10c: angry piglins took 20 -> 4 during one 30-tick move; the world freezes while the model
                    # thinks). A move decided while already hurt (damage_stop False: an escape from fire) still runs on.
                    out = await hurt(ctx, mc, s, hp, a.do, stop=p.damage_stop and not hp.get("end_escape"))
                    if out is not None:
                        return out
                    if held < want and not dodge and getattr(s, "dimension", None) is Dimension.END:
                        # a long End walk listens for the dragon's shot like wait_perch does (live 2026-11-07 END-19: a
                        # 120-tick sprint ran on through a shot into its cloud, 20 -> 14 -> 3.5)
                        shot = await shot_heard(mc)
                        if shot is not None:
                            await mc.release()
                            with contextlib.suppress(Exception):
                                self._fireball_tick = ctx.clock.igt_ticks()
                            hp["notes"].append(f"FIREBALL: '{shot}' while walking: stopped after {held} of {want} ticks; sprint 6+ blocks "
                                               "sideways now, across its line (the next move may step down up to "
                                               f"{END_ESCAPE_DROP} blocks)")
                            break
                    if probe and s.position is not None:
                        if last_pos is not None and math.hypot(s.position.x - last_pos.x, s.position.z - last_pos.z) < MOVE_BLOCKED_BLOCKS and held < want:
                            # live 2026-10-16 run 7: a sprint-jump into a wall went on in 3-tick stretches until the
                            # call ran out of ticks, 0 blocks moved
                            hp["notes"].append(f"BLOCKED: no progress after {held} of {want} ticks (a wall or a rise more than one block high ahead): go around, pillar or tunnel")
                            break
                        last_pos = s.position
                    if gated and held < want and not hp.get("in_lava"):  # (swimming out of lava: no lava gate)
                        blk = hazard_block(s, mc, a.keys, min(want - held, p.chunk_ticks), p.drop_limit, not_lava=self.__dict__.get("_not_lava", ()), ahead_only=not p.damage_stop)
                        if blk is not None:
                            await mc.release()
                            return Outcome.failed(ctx.call, blk[0], blk[1] + f" ({held} of {want} ticks done)")
                if shield:
                    await mc.set_keys(KeyState(sneak=True) if crouched else KeyState())
                if crouched:
                    await mc.wait(SNEAK_BRAKE_TICKS)  # forward is off and the crouch still on while the slide stops
                    if p0 is not None:
                        await crouch_check(ctx, mc, p0, held, hp)
                if pitch0 is not None:  # the probes looked along the path: give the model its pitch back
                    with contextlib.suppress(Exception):
                        s = await frozen_snap(mc)
                        if s.facing is not None:
                            # at least slightly down: a level view rests on the eyes of an enderman 15-25 blocks off and
                            # angers it (live 2026-10-17 pearls run 9)
                            await self._probe_look(ctx, mc, float(s.facing.yaw), end_pitch(max(float(pitch0), MOVE_REST_PITCH), s.dimension), s)
                return None
            opening = await self._attack_opening(mc) if a.do == "attack" else None
            async with mc.holding(keys):
                t0 = ctx.clock.igt_ticks()
                # a long wait (a night walled in) reads once a game second, not every chunk: 12000 ticks in 5-tick
                # chunks would take far longer in wall time than the night itself, and a hit still ends it within 1 s
                chunk = p.chunk_ticks if (a.do != "wait_ticks" or want <= LONG_WAIT_TICKS) else max(p.chunk_ticks, 20)
                while held < want:
                    n = min(chunk, want - held)
                    await mc.wait(n)
                    # the game clock, not the chunk sizes: the captures below run with the keys held
                    held = max(held + n, ctx.clock.igt_ticks() - t0)
                    hp["held"] = held
                    if held >= want:
                        await mc.set_keys(KeyState())  # the last chunk: let go before the read below
                    stop = await poll_aborts(ctx)
                    if stop is not None:
                        return stop
                    s = await mc.snap_motor()
                    # a new hit ends a wait (or a held attack) and hands back, also with no safety, as a move does (live
                    # 2026-10-17 pearls run 3: a provoked enderman hit 20 -> 14 through a 30-tick wait, then 14 -> 3)
                    if opening is not None and getattr(s, "targeted_block", None) not in (None, opening):
                        await mc.set_keys(KeyState())
                        hp["notes"].append(await self._attack_opened(mc, opening, s))
                        return None
                    out = await hurt(ctx, mc, s, hp, a.do, stop=p.damage_stop and not hp.get("end_escape"))
                    if out is not None:
                        return out
            return None
        if a.do == "mine_target":
            s = await mc.snap_motor()
            tb, bid = s.targeted_block, s.targeted_block_id
            if tb is None or not bid or bid.endswith(":air"):
                return Outcome.failed(ctx.call, "direct.no_target", "the F3 targeted-block line names no block")
            if (why := own_floor(s)) is not None:
                return Outcome.failed(ctx.call, "direct.own_floor", why)
            if a.expect:
                from .dsl import item_members

                if bid not in set(item_members(a.expect)):
                    return Outcome.failed(ctx.call, "direct.target_mismatch", f"targeting {bid}, expected {a.expect}")
            params: dict[str, Any] = {"x": tb.x, "y": tb.y, "z": tb.z, "expect_id": bid}
            from .direct2_skill import best_tool

            tool = best_tool(getattr(s, "hotbar", None), bid)  # as mine_at: the best hotbar tool (live 2026-10-13: 33 s
            if tool is not None:  # IGT bare-handed on one cobblestone with a water bucket held)
                params["tool"] = tool
            # under the dig watcher like mine_at (a hit, lava or low air stops it; live 2026-10-23 FULL_rsg_village: 26 s of
            # gravel underwater through the drowning, 20 -> 0)
            out = await guarded(ctx, mc, delegate(ctx, self.registry, "motor.break_block", params), hp, "mine_target", back_out=False)
            if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                if "lava" in (out.detail or "") and isinstance(hp.get("notes"), list):
                    hp["notes"].append(f"mine_target: {out.detail}")  # the break let lava out (sealed or not): the model must know
                return None
            return out
        if a.do == "use":
            if int(a.ticks or 1) >= 5 and await self._shield_hold(ctx, mc, int(a.ticks or 1), hp):
                return None
            if int(a.ticks or 1) >= USE_STILL_TICKS:
                why = await self._still_in_breath(ctx, mc, int(a.ticks or 1))
                if why is not None:
                    return Outcome.failed(ctx.call, "direct.primitive_error", why)
            far = await boat_out_of_reach(mc)
            if far is not None:
                return Outcome.failed(ctx.call, "direct.primitive_error", far)
            target = str((await mc.snap_motor()).targeted_block_id or "")
            out = await delegate(ctx, self.registry, "motor.use_item", {"hold_ticks": int(a.ticks or 1)})
            if any(k in target for k in GUI_BLOCKS):
                with contextlib.suppress(Exception):  # the client-centred cursor's tooltip hides the panel (live 2026-10-27 i2)
                    if await ctx.body.park_after_open():
                        hp["notes"].append(f"use: opened {target.removeprefix('minecraft:')}; the cursor was moved off its slots")
            return None if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL, OutcomeStatus.UNVERIFIED) else out
        if a.do == "craft_item":
            out = await delegate(ctx, self.registry, "motor.craft", {"item": a.item, "n": int(a.n or 1)})
            return None if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) else out
        await mc.ensure_running()
        if a.do == "hotbar":
            r = await body.select_slot(int(a.slot or 1) - 1)
        elif a.do == "inventory":
            r = await (body.open_inventory() if a.action == "open" else body.close_screen())
        elif a.do == "click_slot":
            r = await body.gui_click(int(a.slot or 0), MouseButton.RIGHT if a.button == "right" else MouseButton.LEFT, bool(a.shift))
        elif a.do == "drop":
            s = await mc.snap_motor()
            slot = s.held()
            if slot is None or slot.state is SlotState.UNKNOWN:
                return Outcome.failed(ctx.call, "direct.held_unknown", "the held hotbar slot is not read")
            held = s.held_item()
            if held is not None and held in IRREPLACEABLE_IDS:
                return Outcome.failed(ctx.call, "direct.refused_irreplaceable", f"holding {held}")
            # n drops one by one, a tick apart (the user 2026-10-17, bartering in the wastes: one ingot then a 6 s wait
            # per trade spent 24 ingots in 1400 s; a group of piglins takes one each and the next from the ground)
            n = 1 if a.stack else max(1, int(a.n or 1))
            r = await body.drop(bool(a.stack))
            for _ in range(n - 1):
                if not getattr(r, "ok", True):
                    break
                await mc.wait(1)
                r = await body.drop(False)
        else:  # pragma: no cover - the params model admits no other name
            return Outcome.failed(ctx.call, "direct.primitive_error", f"unknown primitive {a.do}")
        if not getattr(r, "ok", True):
            return Outcome.failed(ctx.call, "direct.primitive_error", f"{a.do}: {getattr(r, 'reason', '')}")
        if getattr(mc, "lockstep", None) is None:  # lockstep: the tap or click already ran its tick; the next read waits for a fresh frame
            await mc.wait(2)  # let the client apply it before the next primitive reads the frame
        return None


CROUCH_MAX_BLOCKS_PER_TICK = 0.11
"""A crouched walk covers about 0.065 block per tick (walking 0.216): over this plus a little slide, the crouch was not held."""


LAND_READS = 8  # reads (2 ticks apart) a jumping player is given to land before a look-ahead


async def settle(mc: Any) -> bool:
    """Wait until the feet stop moving on every axis (two reads a tick apart agree), at most LAND_READS reads; True when
    they were still moving (a look-ahead read then may not match where the camera was drawn)."""
    prev: tuple[float, float, float] | None = None
    moved = False
    for _ in range(LAND_READS):
        with contextlib.suppress(Exception):
            pos = (await mc.snap_motor()).position
            if pos is not None:
                cur = (float(pos.x), float(pos.y), float(pos.z))
                if prev is not None:
                    if max(abs(a - b) for a, b in zip(cur, prev)) < 1e-3:
                        return moved
                    moved = True
                prev = cur
        await mc.wait(1)
    return moved


async def land(mc: Any) -> None:
    """Wait until the feet stop moving up or down (a jump has landed), at most LAND_READS reads. The look-ahead judges
    ground against the block under the feet; from the top of a jump the floor looks like a drop (live 2026-10-23
    FULL_rsg_village: a sprint-jump over gently rising desert stopped 'the ground falls away' at y 67.2; in the sim a
    sprint-jump on flat ground stopped 'DROP AHEAD' after 83 of 120 ticks)."""
    prev = None
    for _ in range(LAND_READS):
        with contextlib.suppress(Exception):
            pos = (await mc.snap_motor()).position
            y = pos.y if pos is not None else None
            if y is not None and prev is not None and abs(y - prev) < 1e-3:
                return
            prev = y
        await mc.wait(2)


async def hold_sneak(ctx: SkillContext, on: bool) -> bool:
    """Pin (or release) the crouch key on a body that supports it (the pixel body); False when the body has no pinned
    crouch, so the caller falls back to holding sneak per action."""
    fn = getattr(ctx.body, "hold_sneak", None)
    if fn is None or not getattr(ctx.body, "lease_active", True):
        return False
    with contextlib.suppress(Exception):
        r = await fn(bool(on))
        return bool(getattr(r, "ok", True))
    return False


async def release_crouch(ctx: SkillContext) -> bool:
    """Unpin the crouch key if sneak mode pinned it; True when it was pinned (pin it again with ``hold_sneak(ctx, True)``)."""
    body = ctx.body
    with contextlib.suppress(Exception):
        pinned = getattr(body, "sneak_pinned", None)  # the leased facade has no keymap / controller (live 2026-10-27)
        if pinned is None:
            pinned = body.keymap.physical("sneak") in body.controller.pinned
        if pinned:
            await hold_sneak(ctx, False)
            return True
    return False


F3_RESTORE_TRIES = 3
"""F3 presses after a chart close that left the debug screen off (each is checked by reading the position back)."""


async def close_profiler_chart(ctx: SkillContext, mc: Any) -> bool | None:
    """Close F3's profiler pie chart and keep the debug screen: F3 off and on again with the crouch key (Shift) up, then
    the chart state F3's own line reads (None: unread). In 1.16 letting go of F3 toggles the debug screen and sets the
    chart to whether Shift is down at that moment, and the crouch is Shift: crouched, F3 twice opens the chart again,
    and Shift+F3 with the screen on turns the whole screen off (live 2026-10-23 RSG-9-r13: bridging crouched, every
    chart close hid F3; actions failed f3_unreadable until a pie_scan brought it back, seven times in 20 minutes)."""
    from rsg.core.input_policy import Chord

    crouched = await release_crouch(ctx)
    try:
        chart: bool | None = True
        for _ in range(2):
            await mc.ensure_running()
            await ctx.body.press_chord(Chord.F3)  # debug off (the chart with it) ...
            await mc.wait(2)
            await ctx.body.press_chord(Chord.F3)  # ... and on again, no Shift down: no chart
            await mc.wait(2)
            chart = getattr(await mc.snap_motor(), "profiler_chart", None)
            if chart is not True:
                break
        # the debug screen itself must end up on: one F3 press the client missed (a slow frame) leaves it off, chart and
        # all (live 2026-10-27 EC2 i1: after each crouched bridge the next action closed the chart left open and lost F3,
        # f3_unreadable, until a pie_scan brought it back; the pilot took to pie_scanning on bridge ends over the lava sea)
        for _ in range(F3_RESTORE_TRIES):
            if getattr(await mc.snap_motor(), "position", None) is not None:
                break
            await ctx.body.press_chord(Chord.F3)
            await mc.wait(2)
            chart = getattr(await mc.snap_motor(), "profiler_chart", None)
        return chart
    finally:
        if crouched:
            await hold_sneak(ctx, True)


async def crouch_check(ctx: SkillContext, mc: Any, p0: Any, held: int, hp: dict[str, Any]) -> None:
    """After a crouched move on level ground: a walking-speed distance means the game did not crouch. Press the crouch
    key again and tell the model (live 2026-10-14: two falls with crouch mode on)."""
    with contextlib.suppress(Exception):
        p1 = (await mc.snap_motor()).position
        if p1 is None or held < 4 or abs(p1.y - p0.y) > 0.4:
            return
        d = math.hypot(p1.x - p0.x, p1.z - p0.z)
        if d > CROUCH_MAX_BLOCKS_PER_TICK * held + 0.25:
            hp["notes"].append(f"crouch check: moved {d:.1f} blocks in {held} ticks, walking speed with crouch on; the crouch key was pressed again (check the next move)")
            await hold_sneak(ctx, True)


def install_direct_skills(registry: SkillRegistry) -> list[str]:
    """Register ``direct.prims`` (idempotent). Returns the names added."""
    if SKILL in registry:
        return []
    registry.register(DirectPrims(registry))
    return [SKILL]


__all__ = ["IRREPLACEABLE_IDS", "REASONS", "SKILL", "TIMED", "DirectPrims", "PrimAction", "PrimsParams", "corridor_hit", "corridor_length", "hazard_block", "heading_of", "hurt", "install_direct_skills"]
