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

import logging
import time
from typing import Any, Awaitable, Callable, Literal, TypeVar


from rsg.core.observation import Detection, ScreenType
from rsg.core.skill import SkillContext
from rsg.core.units import BlockPos, Facing, Vec3

from ..context import MotorConfig, MotorContext, run_primitive
from ..fov import client_profile
from ..geometry import BlockFace, Heading
from ..result import MotorResult
from . import aim as _aim
from . import blocks as _blocks
from . import gui as _gui
from . import items as _items
from . import move as _move
from . import settings as _settings

T = TypeVar("T")


TRACE = logging.getLogger("rsg.motor.trace")
"""One line per primitive call (name, arguments, result, wall and IGT-estimate time). Off by
default (level WARNING); the micro-bench turns it on (INFO) so every trial's run.log shows where
the in-game time went (walks, looks, breaks)."""
TRACE.setLevel(logging.WARNING)


def _short(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:.2f}"
    if isinstance(v, Vec3):
        return f"({v.x:.1f},{v.y:.1f},{v.z:.1f})"
    if isinstance(v, BlockPos):
        return f"[{v.x},{v.y},{v.z}]"
    if isinstance(v, Facing):
        return f"<{v.yaw:.1f},{v.pitch:.1f}>"
    return str(v)[:40]


class _Group:
    def __init__(self, mc: MotorContext) -> None:
        self._mc = mc

    async def _run(self, fn: Callable[..., Awaitable[MotorResult]], *args: Any, **kw: Any) -> MotorResult:
        if not TRACE.isEnabledFor(logging.INFO):
            return await run_primitive(fn(self._mc, *args, **kw))
        clock = getattr(self._mc.ctx, "clock", None)
        t0, g0 = time.monotonic(), _igt(clock)
        r = await run_primitive(fn(self._mc, *args, **kw))
        g1 = _igt(clock)
        a = ", ".join([_short(x) for x in args] + [f"{k}={_short(v)}" for k, v in kw.items() if v is not None])
        data = {k: r.data[k] for k in ("ticks", "steps", "block_id", "refills", "gait") if isinstance(r.data, dict) and k in r.data}
        TRACE.info(
            "%s(%s) -> %s%s wall %.2fs igt %s%s",
            fn.__name__, a, "ok" if r.ok else r.reason, f" {r.detail[:80]}" if (not r.ok and r.detail) else "",
            time.monotonic() - t0, "?" if g0 is None or g1 is None else f"{g1 - g0:.2f}s", f" {data}" if data else "",
        )
        return r


def _igt(clock: Any) -> float | None:
    try:
        return float(clock.igt_seconds_estimate()) if clock is not None else None
    except Exception:  # noqa: BLE001 - tracing never breaks a primitive
        return None


class AimPrimitives(_Group):
    async def look_to(self, facing: Facing, tol_deg: float | None = None, *, stepping: bool | None = None) -> MotorResult:
        return await self._run(_aim.look_to, facing, tol_deg, stepping=stepping)

    async def look_at_point(self, point: Vec3, tol_deg: float | None = None) -> MotorResult:
        return await self._run(_aim.look_at_point, point, tol_deg)

    async def aim_at_detection(self, det: Detection, tol_px: float = 4.0, *, allow_enderman: bool = False) -> MotorResult:
        return await self._run(_aim.aim_at_detection, det, tol_px, allow_enderman=allow_enderman)

    async def align_on_eye(self, *, tol_deg: float | None = None, alignment_fov: float | None = None) -> MotorResult:
        return await self._run(_aim.align_on_eye, tol_deg=tol_deg, alignment_fov=alignment_fov)

    async def align_on_eye_at_fov(self, *, tol_deg: float | None = None, alignment_fov: float | None = None) -> MotorResult:
        """Switch the slider to the alignment FOV (pause tier), align, and restore the FOV."""
        return await self._run(_aim.align_on_eye_at_fov, tol_deg=tol_deg, alignment_fov=alignment_fov)


class LookPrimitives(_Group):
    async def sweep(self, read_fn: _aim.ReadFn, *, step_deg: float = 10.0, span_deg: float = 360.0, fov: float | None | Literal["alignment"] = "alignment", pitch: float | None = None) -> MotorResult:
        """``fov="alignment"`` checks against the client profile's alignment FOV; ``None`` skips the check."""
        f = float(client_profile(self._mc).fov_alignment) if fov == "alignment" else fov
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

    async def throw(self, item: str | None = None, *, allow_end: bool = False) -> MotorResult:
        return await self._run(_items.throw, item, allow_end=allow_end)


class GuiPrimitives(_Group):
    async def read_full_inventory(self, *, close: bool = True, partial_ok: bool = False) -> MotorResult:
        return await self._run(_gui.read_full_inventory, close=close, partial_ok=partial_ok)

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

    async def restore_fov(self) -> MotorResult:
        """Back to the run's client profile ``fov_normal`` (110, Quake Pro)."""
        return await self._run(_settings.set_fov, int(client_profile(self._mc).fov_normal))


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
