"""Track A primitives, grouped the way docs/MODULES.md names them.

    m = Motor(ctx)                                  # ctx: rsg.core.skill.SkillContext
    r = await m.aim.look_to(Facing(90, 0), tol_deg=0.5)
    r = await m.blocks.break_target(BlockPos(3, 64, 7))
    r = await m.move.walk_to((120.5, -40.5), tol=0.3)
    r = await m.gui.craft("minecraft:stone_axe")
    outcome = r.to_outcome(ctx.call)

Every method returns a :class:`~rsg.motor.result.MotorResult` (never raises for an expected
failure; ``NotConfigured``, lease loss, pause errors and cancellation propagate to
``run_skill_call``, which maps them to UNAVAILABLE / CANCELLED / FAILED).
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Literal, TypeVar

from rsg.core.config import ClientSettingsProfile

from rsg.core.observation import Detection, ScreenType
from rsg.core.skill import SkillContext
from rsg.core.units import BlockPos, Facing, Vec3

from ..context import MotorConfig, MotorContext, run_primitive
from ..geometry import BlockFace, Heading
from ..result import MotorResult
from . import aim as _aim
from . import blocks as _blocks
from . import gui as _gui
from . import items as _items
from . import move as _move
from . import settings as _settings

T = TypeVar("T")


class _Group:
    def __init__(self, mc: MotorContext) -> None:
        self._mc = mc

    async def _run(self, fn: Callable[..., Awaitable[MotorResult]], *args: Any, **kw: Any) -> MotorResult:
        return await run_primitive(fn(self._mc, *args, **kw))


class AimPrimitives(_Group):
    async def look_to(self, facing: Facing, tol_deg: float | None = None, *, stepping: bool | None = None) -> MotorResult:
        return await self._run(_aim.look_to, facing, tol_deg, stepping=stepping)

    async def look_at_point(self, point: Vec3, tol_deg: float | None = None) -> MotorResult:
        return await self._run(_aim.look_at_point, point, tol_deg)

    async def aim_at_detection(self, det: Detection, tol_px: float = 4.0, *, allow_enderman: bool = False) -> MotorResult:
        return await self._run(_aim.aim_at_detection, det, tol_px, allow_enderman=allow_enderman)

    async def align_on_eye(self, *, tol_deg: float | None = None, alignment_fov: float | None = None) -> MotorResult:
        return await self._run(_aim.align_on_eye, tol_deg=tol_deg, alignment_fov=alignment_fov)


class LookPrimitives(_Group):
    async def sweep(self, read_fn: _aim.ReadFn, *, step_deg: float = 10.0, span_deg: float = 360.0, fov: float | None | Literal["alignment"] = "alignment", pitch: float | None = None) -> MotorResult:
        """``fov="alignment"`` checks against the client profile's alignment FOV; ``None`` skips the check."""
        f = float(ClientSettingsProfile().fov_alignment) if fov == "alignment" else fov
        return await self._run(_aim.sweep, read_fn, step_deg=step_deg, span_deg=span_deg, fov=f, pitch=pitch)


class BlockPrimitives(_Group):
    async def break_target(self, target: BlockPos, **kw: Any) -> MotorResult:
        return await self._run(_blocks.break_target, target, **kw)

    async def place_on(self, face: BlockFace, item: str, **kw: Any) -> MotorResult:
        return await self._run(_blocks.place_on, face, item, **kw)

    async def probe(self, cell: BlockPos) -> _blocks.CellProbe:
        return await _blocks.probe_cell(self._mc, cell)


class MovePrimitives(_Group):
    async def walk_to(self, target: Vec3 | tuple[float, float], tol: float = 0.35, **kw: Any) -> MotorResult:
        return await self._run(_move.walk_to, target, tol, **kw)

    async def center(self, cell: BlockPos | None = None, tol: float | None = None) -> MotorResult:
        return await self._run(_move.center, cell, tol)

    async def staircase_down(self, target_y: int, heading: Heading | str | float | None = None, **kw: Any) -> MotorResult:
        return await self._run(_move.staircase_down, target_y, heading, **kw)

    async def staircase_up(self, target_y: int, heading: Heading | str | float | None = None, **kw: Any) -> MotorResult:
        return await self._run(_move.staircase_up, target_y, heading, **kw)

    async def pillar_up(self, n: int, item: str, **kw: Any) -> MotorResult:
        return await self._run(_move.pillar_up, n, item, **kw)

    async def sneak_bridge(self, heading: Heading | str | float, n: int, item: str, **kw: Any) -> MotorResult:
        return await self._run(_move.sneak_bridge, heading, n, item, **kw)

    async def tunnel(self, heading: Heading | str | float, n: int, *, width: int = 2, trench: bool = True, tool: str | None = None, allow_outside_ring: bool = False) -> MotorResult:
        return await self._run(_move.tunnel, heading, n, width=width, trench=trench, tool=tool, allow_outside_ring=allow_outside_ring)


class ItemPrimitives(_Group):
    async def select(self, item: str, **kw: Any) -> MotorResult:
        return await self._run(_items.select, item, **kw)

    async def use(self, hold_ticks: int = 1, *, expect_count_delta: int | None = None, **kw: Any) -> MotorResult:
        return await self._run(_items.use, hold_ticks, expect_count_delta=expect_count_delta, **kw)

    async def eat(self, **kw: Any) -> MotorResult:
        return await self._run(_items.eat, **kw)

    async def throw(self, item: str | None = None) -> MotorResult:
        return await self._run(_items.throw, item)


class GuiPrimitives(_Group):
    async def read_full_inventory(self, *, close: bool = True) -> MotorResult:
        return await self._run(_gui.read_full_inventory, close=close)

    async def open_block(self, block: BlockPos, expect: tuple[ScreenType, ...], *, allow_guarded: bool = False) -> MotorResult:
        return await self._run(_gui.open_block, block, expect, allow_guarded=allow_guarded)

    async def close(self) -> MotorResult:
        return await self._run(_gui.close_screen)

    async def craft(self, item: str, n: int = 1, *, use_recipe_book: bool = True) -> MotorResult:
        return await self._run(_gui.craft, item, n, use_recipe_book=use_recipe_book)

    async def smelt(self, input_item: str, n: int, fuel_item: str, fuel_n: int, **kw: Any) -> MotorResult:
        return await self._run(_gui.smelt, input_item, n, fuel_item, fuel_n, **kw)

    async def furnace_collect(self) -> MotorResult:
        return await self._run(_gui.furnace_collect)

    async def chest_put(self, item: str, n: int | None = None, *, variant: str | None = None) -> MotorResult:
        return await self._run(_gui.chest_put, item, n, variant=variant)

    async def chest_take(self, item: str, n: int | None = None, *, variant: str | None = None) -> MotorResult:
        return await self._run(_gui.chest_take, item, n, variant=variant)


class SettingsPrimitives(_Group):
    async def set_fov(self, value: int) -> MotorResult:
        return await self._run(_settings.set_fov, value)


class Motor:
    """The primitive library bound to one skill call."""

    def __init__(self, ctx: SkillContext, *, config: MotorConfig | None = None) -> None:
        self.mc = MotorContext(ctx, config=config)
        self.aim = AimPrimitives(self.mc)
        self.look = LookPrimitives(self.mc)
        self.blocks = BlockPrimitives(self.mc)
        self.move = MovePrimitives(self.mc)
        self.items = ItemPrimitives(self.mc)
        self.gui = GuiPrimitives(self.mc)
        self.settings = SettingsPrimitives(self.mc)


__all__ = [
    "AimPrimitives",
    "BlockPrimitives",
    "GuiPrimitives",
    "ItemPrimitives",
    "LookPrimitives",
    "Motor",
    "MovePrimitives",
    "SettingsPrimitives",
]
