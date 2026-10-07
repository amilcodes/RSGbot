"""Frame builders for sentinel tests (tests/supervisor/test_sentinel*.py). Never used at run time."""

from __future__ import annotations

from rsg.core.catalogs import load_alarms
from rsg.core.items import ItemStack, SlotReading, SlotState
from rsg.core.observation import F3Readout, HazardKind, HazardObservation, HudState, ScreenState, ScreenType
from rsg.core.units import BlockPos, Dimension, Facing, Vec3

from ..alarms import AlarmHit, validate_alarm
from ..testing import sup_view

__all__ = ["f3", "free_fall", "jump_down", "hb", "hit", "hud", "lava_hz", "slot", "under_feet_fluid", "unknown_slot", "view"]


def f3(x=0.5, y=64.0, z=0.5, *, dim=Dimension.OVERWORLD, fluid=None, fluid_id=None, block=None, block_id=None):
    return F3Readout(xyz=Vec3(x, y, z), facing=Facing(0.0, 30.0), dimension=dim, targeted_fluid=fluid, targeted_fluid_id=fluid_id, targeted_block=block, targeted_block_id=block_id)


def slot(item=None):
    if item is None:
        return SlotReading(state=SlotState.EMPTY)
    return SlotReading(state=SlotState.STACK, stack=ItemStack(item=item, count=1))


def unknown_slot():
    return SlotReading(state=SlotState.UNKNOWN)


def hud(health=20.0, *, on_fire=False, lava=False, underwater=False, hotbar=None, hunger=20):
    hb_ = tuple(hotbar) if hotbar is not None else ()
    if hb_ and len(hb_) < 9:
        hb_ = hb_ + tuple(slot() for _ in range(9 - len(hb_)))
    return HudState(health=health, hunger=hunger, on_fire=on_fire, in_lava_overlay=lava, underwater=underwater, hotbar=hb_, air=10)


def hb(*items):
    return hud(hotbar=[slot(i) for i in items])


def lava_hz(d, pos=None):
    return HazardObservation(kind=HazardKind.LAVA, distance_est=d, position=pos, confidence=0.9)


def under_feet_fluid():
    """F3 at 10.5, 64, -3.5 looking at a lava cell directly below the feet."""
    return f3(x=10.5, y=64.0, z=-3.5, fluid=BlockPos(10, 63, -4), fluid_id="minecraft:lava")


def view(tick, seq=None, **kw):
    """A frame at IGT ``tick`` with F3, HUD, hazards, detections and screen read (override any)."""
    kw.setdefault("f3", f3())
    kw.setdefault("hud", hud())
    kw.setdefault("hazards", [])
    kw.setdefault("detections", [])
    kw.setdefault("screen", ScreenState(screen=ScreenType.IN_GAME))
    return sup_view(tick, seq=seq if seq is not None else tick + 1, **kw)


def hit(alarm_id, tick=0, detail="test"):
    a = load_alarms().get(alarm_id)
    return AlarmHit(alarm=a, action="pause", detail=detail, tick=tick, params=validate_alarm(a))


def free_fall(y0, ticks):
    """Vanilla player free fall from rest: (tick, y) per tick."""
    y, v, out = y0, 0.0, [(0, y0)]
    for t in range(1, ticks + 1):
        v = (v - 0.08) * 0.98
        y += v
        out.append((t, y))
    return out


def jump_down(y0, drop):
    """A jump off a ledge ``drop`` blocks high (vanilla jump velocity 0.42, then gravity and drag):
    the Y of every tick until landing."""
    y, v, out = y0, 0.42, [y0]
    while True:
        y += v
        v = (v - 0.08) * 0.98
        if y <= y0 - drop:
            out.append(y0 - drop)
            return out + [y0 - drop]
        out.append(y)
