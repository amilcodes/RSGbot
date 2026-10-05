"""``nether.travel``: fixed-height travel above the lava sea, tunnelling or bridging with walls.

The cautious rules (Tutorial:Nether survival, the playbook's "Nether search" section):

* travel at one fixed height at least ``travel_clearance_blocks`` above the lava sea (fact
  ``nether.lava_sea_y``), climbing a staircase first when the player is lower;
* along cardinal legs (the longer axis first): walk while the way is open; where a wall stops
  the walk, cut the 2-wide trench tunnel (``motor.tunnel``, never the plain 1x2 cut that
  ``gate.nether.walled_crossings`` forbids);
* where the floor ends (a drop, lava or a void ahead), sneak-bridge one block at a time with
  ghast-proof blocks and put a wall block on both sides of every bridge cell (a walled bridge,
  crossed sneaking);
* when stopping, plant a warped fungus on valid soil beside the player (hoglins keep away from
  it, fact ``hoglin.avoids_warped_fungus_blocks``).

Every motor primitive keeps its own refusals (lava ahead, drops, the lava-sea clearance,
never digging underfoot or overhead). Evidence: the F3 position at the target.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Facing, Vec3
from rsg.motor.geometry import BlockFace, Face, Heading, feet_block
from rsg.skills.survival.base import SkillFailure
from rsg.skills.survival.builder import Builder

from .base import F3, HUD, IN_NETHER, NetherRun, NetherSkill, make_spec
from .geometry import manhattan_legs, travel_level

NAME = "nether.travel"
WARPED_FUNGUS = "minecraft:warped_fungus"
BRIDGE_REASONS = frozenset({"motor.drop_ahead", "motor.void_ahead", "motor.lava_ahead"})
WALL_REASONS = frozenset({"motor.blocked", "motor.no_progress"})
FATAL = frozenset({"core.death", "motor.fell", "motor.f3_unreadable", "motor.took_damage"})


class TravelParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    x: float | None = None
    z: float | None = None
    to: str | None = Field(None, description="a coordinate-book kind to travel to (bastion, fortress, nether_portal, warped_forest, blaze_spawner)")
    stop_blocks: float = Field(3.0, ge=0.5, le=64.0)
    mode: str = Field("auto", pattern="^(auto|walk|tunnel)$")
    plant_fungus: bool | None = None

    @model_validator(mode="after")
    def _target(self) -> "TravelParams":
        if (self.x is None) != (self.z is None):
            raise ValueError("give both x and z")
        return self


DEFAULT_TARGETS = (CoordKind.BLAZE_SPAWNER, CoordKind.FORTRESS, CoordKind.BASTION)
"""Without a target: the structure the run committed to (``chosen``), else the nearest of these."""


def resolve_target(run: NetherRun, p: TravelParams, pos: Vec3) -> Vec3:
    """The travel target: x/z, the nearest entry of kind ``to``, or the chosen / nearest structure."""
    if p.x is not None and p.z is not None:
        return Vec3(float(p.x), pos.y, float(p.z))
    if p.to is not None:
        try:
            kinds: tuple[CoordKind, ...] = (CoordKind(str(p.to)),)
        except ValueError as exc:
            raise SkillFailure("nether.travel_blocked", f"unknown coordinate kind {p.to!r}") from exc
    else:
        kinds = DEFAULT_TARGETS
    entries = [e for k in kinds for e in run.view.coords.query(k, Dimension.NETHER)]
    if not entries:
        raise SkillFailure("nether.travel_blocked", f"no {'/'.join(k.value for k in kinds)} entry in the coordinate book")
    chosen = [e for e in entries if e.attrs.get("chosen") is True]
    e = min(chosen or entries, key=lambda e: e.pos.horizontal_distance(pos))
    return Vec3(e.pos.x, pos.y, e.pos.z)


async def bridge_step(run: NetherRun, heading: Heading, b: Builder) -> bool:
    """One walled bridge step: a floor block ahead (sneaking), then a wall block on each side of
    the new cell at feet level. Returns False when the primitive refused or the ground was reached."""
    r = await run.m.move.sneak_bridge(heading, 1, await b.material(), allow_over_lava=True, stop_at_ground=True)
    run.keep(r)
    if not r.ok:
        if r.reason in FATAL:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        return False
    if run.ncfg.bridge_walls:
        s, pos = await run.position()
        here = feet_block(pos)
        for side in (heading.left, heading.right):
            cell = here.offset(side.dx, 0, side.dz)
            try:
                await b.place(cell, stands=(here,))
            except SkillFailure as f:
                if f.reason in FATAL:
                    raise
                run.note(f"bridge wall {cell}: {f.reason}")
    return r.data.get("reached") is None


async def travel(run: NetherRun, target: Vec3, *, stop_blocks: float, mode: str = "auto") -> Vec3:
    """Travel to ``target`` (x/z) at a fixed safe height. Returns the final position."""
    s, pos = await run.position()
    level = travel_level(feet_block(pos).y, run.nf.lava_sea_y, run.ncfg.travel_clearance_blocks)
    if feet_block(pos).y < level:
        r = await run.m.move.staircase_up(level, Heading.from_yaw(s.facing.yaw if s.facing else 0.0))
        run.keep(r)
        if not r.ok and r.reason in FATAL:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
    b = Builder(run, materials=run.ncfg.building_blocks)
    seg = run.ncfg.travel_segment_blocks
    bridged = 0
    for _ in range(64):
        s, pos = await run.position()
        if pos.horizontal_distance(target) <= stop_blocks:
            return pos
        legs = manhattan_legs(pos, target)
        if not legs:
            return pos
        heading, n = legs[0]
        n = min(n, seg)
        goal = Vec3(pos.x + heading.dx * n, pos.y, pos.z + heading.dz * n)
        if mode == "tunnel":
            r = await run.m.move.tunnel(heading, n, width=2, trench=True, tool=await b.best_tool())
        else:
            r = await run.m.move.walk_to(goal, 0.5)
        run.keep(r)
        if r.ok:
            continue
        if r.reason in FATAL:
            raise SkillFailure.from_motor(r, partial=bool(run.evidence))
        if r.reason in WALL_REASONS and mode != "walk":
            r2 = await run.m.move.tunnel(heading, min(n, 8), width=2, trench=True, tool=await b.best_tool())
            run.keep(r2)
            if r2.ok or r2.partial:
                continue
            if r2.reason in FATAL:
                raise SkillFailure.from_motor(r2, partial=bool(run.evidence))
            raise SkillFailure("nether.travel_blocked", f"tunnel {heading.name.lower()}: {r2.reason} {r2.detail}", partial=bool(run.evidence))
        if r.reason in BRIDGE_REASONS or (mode == "tunnel" and r.reason in WALL_REASONS):
            stepped = 0
            while stepped < run.ncfg.max_bridge_blocks - bridged:
                if not await bridge_step(run, heading, b):
                    break
                stepped += 1
            bridged += stepped
            if stepped == 0:
                raise SkillFailure("nether.travel_blocked", f"cannot bridge {heading.name.lower()} ({r.reason})", partial=bool(run.evidence))
            continue
        raise SkillFailure("nether.travel_blocked", f"{r.reason} {r.detail}", partial=bool(run.evidence))
    raise SkillFailure("nether.travel_blocked", "too many legs", partial=bool(run.evidence))


async def plant_fungus(run: NetherRun) -> bool:
    """Plant a carried warped fungus on valid soil beside the player (hoglin repellent)."""
    s = await run.snap(HUD, F3)
    if s.hotbar_index_of(WARPED_FUNGUS) is None and (run.view.inventory.count(WARPED_FUNGUS) or 0) <= 0:
        return False
    pos = s.position
    if pos is None:
        return False
    here = feet_block(pos)
    soil = set(run.nf.fungus_soil)
    for h in (Heading.SOUTH, Heading.WEST, Heading.NORTH, Heading.EAST):
        floor = here.offset(h.dx, -1, h.dz)
        r = await run.m.aim.look_to(Facing(h.yaw, 60.0), tol_deg=5.0, stepping=False)
        run.keep(r)
        s = await run.snap(F3)
        if s.targeted_block != floor or s.targeted_block_id not in soil:
            continue
        r = await run.m.blocks.place_on(BlockFace(floor, Face.UP), WARPED_FUNGUS, expect_block=WARPED_FUNGUS)
        run.keep(r)
        if r.ok:
            return True
    return False


async def _travel(run: NetherRun, p: TravelParams) -> Outcome:
    await run.require_nether()
    s, pos = await run.position()
    target = resolve_target(run, p, pos)
    final = await travel(run, target, stop_blocks=p.stop_blocks, mode=p.mode)
    s, final = await run.position()
    run.add_evidence([s.f3_evidence(f"at {final.x:.1f},{final.y:.1f},{final.z:.1f}, {final.horizontal_distance(target):.1f} from the target")])
    plant = p.plant_fungus if p.plant_fungus is not None else run.ncfg.plant_fungus_on_stop
    if plant:
        run.data["fungus_planted"] = await plant_fungus(run)
    run.data["position"] = (final.x, final.y, final.z)
    return run.succeeded(f"travelled to within {final.horizontal_distance(target):.1f} blocks of the target")


TRAVEL = NetherSkill(
    make_spec(
        NAME,
        "Fixed-height Nether travel above the lava sea: walk, 2-wide trench tunnel, walled sneak-bridges",
        TravelParams,
        6000,
        36_000,
        tags=("lava_adjacent",),
        risk=RiskClass.MEDIUM,
        phases=("nether_search", "pearls", "fortress", "exit_locate"),
        preconditions=(IN_NETHER,),
    ),
    _travel,
)

__all__ = ["TRAVEL", "TravelParams", "bridge_step", "plant_fungus", "resolve_target", "travel"]

