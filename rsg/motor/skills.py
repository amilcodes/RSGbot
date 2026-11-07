"""The ``motor.*`` skills: each primitive as a registered, gate-tagged, budgeted skill.

These are what the option generator can offer and the arbiter can call directly (the
larger set pieces in M12-M15 call the primitive functions instead). Each skill:

* validates typed params (``SkillSpec.params_model``), so a directive or an arbiter cannot
  pass a bed to ``motor.place_block`` or a width-1 cut to ``motor.tunnel``;
* declares the gate tags of everything it can do (docs/MODULES.md vocabulary), so the gate
  catalog removes it when a gate is active. Things the primitive *refuses* whatever the
  params (breaking underfoot, swords, beds outside the Overworld, flammables near lava, lava
  buckets, pearls through a generic use, jumping or leaving the pillar ring in the End)
  need no tag, because no param of the skill can unlock them;
* runs the primitive and maps its :class:`~rsg.motor.result.MotorResult` to an Outcome
  (SUCCEEDED only with observational evidence, UNVERIFIED without);
* implements ``safe_idle``: release everything and stand still sneaking.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rsg.core.body import KeyState
from rsg.core.items import is_bed, is_sword
from rsg.core.observation import ScreenType
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.core.units import BlockPos, Facing

from .context import MotorContext, run_primitive
from .fov import client_profile
from .geometry import BlockFace, Face, Heading
from .primitives import aim, blocks, gui, items, move, settings
from .result import MotorResult

HeadingName = Literal["south", "west", "north", "east"]
FaceName = Literal["up", "down", "north", "south", "east", "west"]


class _P(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LookToParams(_P):
    yaw: float = Field(ge=-180.0, le=180.0)
    pitch: float = Field(ge=-90.0, le=90.0)
    tol_deg: float = Field(0.5, ge=0.05, le=10.0)


class AimAtDetectionParams(_P):
    cls_prefix: str = Field(min_length=1)
    track_id: int | None = None
    tol_px: float = Field(4.0, ge=0.5, le=50.0)


class AlignOnEyeParams(_P):
    tol_deg: float | None = Field(None, ge=0.01, le=1.0)  # None: MotorConfig.eye_align_tol_deg
    alignment_fov: int | None = Field(None, ge=1, le=179)  # None: the run's client profile fov_alignment (switched to and restored)


class SweepParams(_P):
    signal: Literal["entities_rendered", "bastion_signal", "pie_spawner"] = "entities_rendered"
    step_deg: float = Field(10.0, ge=1.0, le=90.0)
    span_deg: float = Field(360.0, ge=10.0, le=360.0)
    fov: int | None = Field(None, ge=1, le=179)  # None: the run's client profile fov_alignment (switched to and restored)
    pitch: float | None = Field(None, ge=-90.0, le=90.0)


class BlockParams(_P):
    x: int
    y: int
    z: int

    def pos(self) -> BlockPos:
        return BlockPos(self.x, self.y, self.z)


class BreakBlockParams(BlockParams):
    tool: str | None = None
    expect_id: str | None = None


class PlaceBlockParams(BlockParams):
    face: FaceName
    item: str
    expect_block: str | None = None

    @field_validator("item")
    @classmethod
    def _no_beds_or_swords(cls, v: str) -> str:
        if is_bed(v):
            raise ValueError("beds are placed only by the survival and endgame bed skills")
        if is_sword(v):
            raise ValueError("swords are never used (gate.weapon.no_sword)")
        if v.endswith("_bucket"):
            raise ValueError("fluids are placed by the portal, extinguish and MLG skills, not motor.place_block (gate.portal.water_before_lava)")
        return v


class WalkToParams(_P):
    x: float
    z: float
    tol: float = Field(0.35, ge=0.1, le=8.0)


class StaircaseParams(_P):
    target_y: int = Field(ge=1, le=255)
    heading: HeadingName | None = None
    tool: str | None = None
    allow_outside_ring: bool = False  # gate.end.inside_pillar_ring off (the direct pilot: from the arrival platform, around a pillar)


class PillarParams(_P):
    n: int = Field(ge=1, le=32)
    item: str


class BridgeParams(_P):
    heading: HeadingName
    n: int = Field(ge=1, le=64)
    item: str


class TunnelParams(_P):
    heading: HeadingName
    n: int = Field(ge=1, le=256)
    tool: str | None = None
    allow_outside_ring: bool = False


class SelectParams(_P):
    item: str
    variant: str | None = None


class UseParams(_P):
    hold_ticks: int = Field(1, ge=1, le=100)
    expect_count_delta: int | None = Field(None, ge=-64, le=64)


class EatParams(_P):
    food: str | None = None
    until_hunger: int | None = Field(None, ge=1, le=20)
    before_fight: bool = False


class ThrowParams(_P):
    item: str | None = None
    # a pearl in the End, for a throw whose landing is known to be over ground: the pit lob (pearl_in) or straight down
    # onto the island under a falling player (pearl_down); the void gate stands for every other pearl there
    allow_end: bool = False


class CraftParams(_P):
    item: str
    n: int = Field(1, ge=1, le=64)
    use_recipe_book: bool = True
    station: tuple[int, int, int] | None = None


class SmeltParams(_P):
    input_item: str
    n: int = Field(ge=1, le=64)
    fuel_item: str
    fuel_n: int = Field(ge=0, le=64)
    wait: bool = True


class ChestParams(_P):
    item: str
    n: int | None = Field(None, ge=1, le=64 * 27)
    variant: str | None = None


class OpenBlockParams(BlockParams):
    screen: Literal["crafting_table", "furnace", "chest_small", "chest_large"]


class SetFovParams(_P):
    value: int = Field(ge=1, le=179)  # the slider range is checked against the options.fov_range fact


Runner = Callable[[MotorContext, Any], Awaitable[MotorResult]]

_SIGNALS: dict[str, aim.ReadFn] = {
    "entities_rendered": aim.entities_rendered,
    "bastion_signal": aim.bastion_signal,
    "pie_spawner": aim.pie_slice("mob_spawner"),
}


class MotorSkill:
    """A registered skill that runs one primitive."""

    def __init__(self, spec: SkillSpec, runner: Runner) -> None:
        self.spec = spec
        self._runner = runner

    async def run(self, ctx: SkillContext) -> Outcome:
        mc = MotorContext(ctx)
        params = self.spec.params_model.model_validate(ctx.call.params) if self.spec.params_model is not None else None
        result = await run_primitive(self._runner(mc, params))
        return result.to_outcome(ctx.call)

    async def safe_idle(self, ctx: SkillContext) -> None:
        await safe_idle(ctx)


async def safe_idle(ctx: SkillContext) -> None:
    """Release everything and stand still, sneaking (keeps the player on any edge)."""
    if not ctx.body.lease_active or ctx.clock.paused:
        return
    await ctx.body.release_all()
    await ctx.body.set_keys(KeyState(sneak=True))


def _spec(name: str, summary: str, params: type[BaseModel] | None, budget: int, max_budget: int, *, tags: tuple[str, ...] = (), risk: RiskClass = RiskClass.LOW, caps: tuple[str, ...] = ()) -> SkillSpec:
    return SkillSpec(
        name=name,
        summary=summary,
        params_model=params,
        default_tick_budget=budget,
        max_tick_budget=max_budget,
        required_capabilities=caps,
        gate_tags=tags,
        risk=risk,
        realtime_safe_idle=True,
    )



def _sweep_at_fov(mc: MotorContext, p: "SweepParams") -> Awaitable[MotorResult]:
    """``motor.sweep`` at the requested FOV (default: the profile's alignment FOV), switched
    through the options menu and restored afterwards in the pause tier."""
    want = float(p.fov if p.fov is not None else client_profile(mc).fov_alignment)
    return aim.at_fov(mc, want, lambda: aim.sweep(mc, _SIGNALS[p.signal], step_deg=p.step_deg, span_deg=p.span_deg, fov=want, pitch=p.pitch))

async def _detection_target(mc: MotorContext, p: AimAtDetectionParams) -> MotorResult:
    s = await mc.snap()
    cands = [d for d in s.detections_of(p.cls_prefix) if p.track_id is None or d.track_id == p.track_id]
    if not cands:
        return MotorResult.failure("motor.target_not_visible", f"no {p.cls_prefix} detection")
    det = min(cands, key=lambda d: (abs(d.yaw_offset_deg or 0.0) + abs(d.pitch_offset_deg or 0.0)))
    return await aim.aim_at_detection(mc, det, p.tol_px)


def _heading(name: str | None) -> Heading | None:
    return None if name is None else Heading.parse(name)


MOTOR_SKILLS: tuple[MotorSkill, ...] = (
    MotorSkill(
        _spec("motor.look_to", "Turn the camera to an F3 yaw/pitch (closed loop, move-pause-check)", LookToParams, 200, 1200, tags=("look_at_enderman",), risk=RiskClass.SAFE),
        lambda mc, p: aim.look_to(mc, Facing(p.yaw, p.pitch), p.tol_deg),
    ),
    MotorSkill(
        _spec("motor.aim_at_detection", "Centre the crosshair on a detected entity or block (never an enderman)", AimAtDetectionParams, 200, 1200, risk=RiskClass.SAFE),
        _detection_target,
    ),
    MotorSkill(
        _spec("motor.align_on_eye", "Align on the hovering thrown eye at the alignment FOV; F3 yaw with error", AlignOnEyeParams, 120, 400, risk=RiskClass.SAFE),
        lambda mc, p: aim.align_on_eye_at_fov(mc, tol_deg=p.tol_deg, alignment_fov=p.alignment_fov if p.alignment_fov is not None else client_profile(mc).fov_alignment),
    ),
    MotorSkill(
        _spec("motor.sweep", "Yaw sweep reading the entity counter or a pie slice; peak bearing", SweepParams, 400, 2400, tags=("look_at_enderman",), risk=RiskClass.SAFE),
        lambda mc, p: _sweep_at_fov(mc, p),
    ),
    MotorSkill(
        _spec("motor.break_block", "Break one block (never underfoot or overhead), F3-verified", BreakBlockParams, 400, 2400, tags=("lava_adjacent",)),
        lambda mc, p: blocks.break_target(mc, p.pos(), tool=p.tool, expect_id=p.expect_id),
    ),
    MotorSkill(
        _spec("motor.place_block", "Place a block against a chosen face, F3- and hotbar-verified", PlaceBlockParams, 200, 1200),
        lambda mc, p: blocks.place_on(mc, BlockFace(p.pos(), Face.parse(p.face)), p.item, expect_block=p.expect_block),
    ),
    MotorSkill(
        _spec("motor.walk_to", "Walk to an x/z coordinate; sneaks near edges, stops before lava and drops (no jumps, no leaving the pillar ring in the End)", WalkToParams, 1200, 12000, risk=RiskClass.MEDIUM),
        lambda mc, p: move.walk_to(mc, (p.x, p.z), p.tol),
    ),
    MotorSkill(
        _spec("motor.staircase_down", "Dig a diagonal staircase down to a target Y (never straight down)", StaircaseParams, 2400, 24000, tags=("lava_adjacent",), risk=RiskClass.MEDIUM),
        lambda mc, p: move.staircase_down(mc, p.target_y, _heading(p.heading), tool=p.tool, allow_outside_ring=p.allow_outside_ring),
    ),
    MotorSkill(
        _spec("motor.staircase_up", "Dig a staircase up to a target Y without breaking overhead", StaircaseParams, 2400, 24000, tags=("lava_adjacent", "jump_near_dragon"), risk=RiskClass.MEDIUM),
        lambda mc, p: move.staircase_up(mc, p.target_y, _heading(p.heading), tool=p.tool, allow_outside_ring=p.allow_outside_ring),
    ),
    MotorSkill(
        _spec("motor.pillar_up", "Jump-place blocks under the feet (refused in the End)", PillarParams, 400, 2400, tags=("climb_pillar", "stand_on_pillar"), risk=RiskClass.MEDIUM),
        lambda mc, p: move.pillar_up(mc, p.n, p.item),
    ),
    MotorSkill(
        _spec("motor.sneak_bridge", "Sneak-bridge n blocks along a heading (refused next to lava)", BridgeParams, 1200, 12000, tags=("leave_pillar_ring",), risk=RiskClass.HIGH),
        lambda mc, p: move.sneak_bridge(mc, p.heading, p.n, p.item),
    ),
    MotorSkill(
        _spec("motor.tunnel", "Tunnel at a fixed Y in a 2-wide trench (left floor one lower)", TunnelParams, 2400, 48000, tags=("lava_adjacent",), risk=RiskClass.MEDIUM),
        lambda mc, p: move.tunnel(mc, p.heading, p.n, width=2, trench=True, tool=p.tool),
    ),
    MotorSkill(
        _spec("motor.tunnel_1x2", "Plain 1x2 tunnel (Overworld only; gated in the Nether)", TunnelParams, 2400, 48000, tags=("tunnel_1x2_plain", "lava_adjacent"), risk=RiskClass.MEDIUM),
        lambda mc, p: move.tunnel(mc, p.heading, p.n, width=1, trench=False, tool=p.tool, allow_outside_ring=p.allow_outside_ring),
    ),
    MotorSkill(
        _spec("motor.select_item", "Put an item in the hand (hotbar key or inventory swap)", SelectParams, 100, 600, risk=RiskClass.SAFE),
        lambda mc, p: items.select(mc, p.item, variant=p.variant),
    ),
    MotorSkill(
        _spec("motor.use_item", "Hold use (never a pearl, bed, lava bucket, pumpkin or flammable near lava); verified by the expected hotbar count change", UseParams, 100, 600),
        lambda mc, p: items.use(mc, p.hold_ticks, expect_count_delta=p.expect_count_delta),
    ),
    MotorSkill(
        _spec("motor.eat", "Eat safe food until the HUD hunger target", EatParams, 400, 1200, risk=RiskClass.SAFE),
        lambda mc, p: items.eat(mc, food=p.food, until_hunger=p.until_hunger, before_fight=p.before_fight),
    ),
    MotorSkill(
        _spec("motor.throw", "Throw the held throwable (pearls refused in the End unless allow_end)", ThrowParams, 40, 200, tags=("pearl_throw",)),
        lambda mc, p: items.throw(mc, p.item, allow_end=p.allow_end),
    ),
    MotorSkill(
        _spec("motor.read_full_inventory", "Open the inventory and read every slot (ledger evidence)", None, 100, 400, risk=RiskClass.SAFE),
        lambda mc, p: gui.read_full_inventory(mc),
    ),
    MotorSkill(
        _spec("motor.open_block", "Open a crafting table, furnace or chest screen", OpenBlockParams, 100, 400, tags=("open_chest",)),
        lambda mc, p: gui.open_block(mc, p.pos(), (ScreenType(p.screen),)),
    ),
    MotorSkill(
        _spec("motor.close_screen", "Close the open screen", None, 40, 200, risk=RiskClass.SAFE),
        lambda mc, p: gui.close_screen(mc),
    ),
    MotorSkill(
        _spec("motor.craft", "Craft an item (recipe book, manual 2x2/3x3 fallback)", CraftParams, 400, 2400, risk=RiskClass.SAFE),
        lambda mc, p: gui.craft(mc, p.item, p.n, use_recipe_book=p.use_recipe_book, station=BlockPos(*p.station) if p.station else None),
    ),
    MotorSkill(
        _spec("motor.smelt", "Load the open furnace, wait, take the output", SmeltParams, 2400, 24000),
        lambda mc, p: gui.smelt(mc, p.input_item, p.n, p.fuel_item, p.fuel_n, wait=p.wait),
    ),
    MotorSkill(
        _spec("motor.chest_put", "Move items from the player into the open chest", ChestParams, 200, 1200, tags=("open_chest", "store_irreplaceables")),
        lambda mc, p: gui.chest_put(mc, p.item, p.n, variant=p.variant),
    ),
    MotorSkill(
        _spec("motor.chest_take", "Move items from the open chest into the player inventory", ChestParams, 200, 1200, tags=("open_chest",)),
        lambda mc, p: gui.chest_take(mc, p.item, p.n, variant=p.variant),
    ),
    MotorSkill(
        _spec("motor.set_fov", "Set the FOV slider through the options menu (pause tier)", SetFovParams, 100, 400, risk=RiskClass.SAFE, caps=("can_pause",)),
        lambda mc, p: settings.set_fov(mc, p.value),
    ),
)

MOTOR_SKILL_NAMES: tuple[str, ...] = tuple(s.spec.name for s in MOTOR_SKILLS)


def register_motor_skills(registry: SkillRegistry) -> list[str]:
    """Register every ``motor.*`` skill. Returns the names registered."""
    for s in MOTOR_SKILLS:
        registry.register(s)
    return list(MOTOR_SKILL_NAMES)
