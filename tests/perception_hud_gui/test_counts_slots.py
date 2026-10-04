"""Stack counts and single-slot reading (empty vs unknown, counts, hover, durability)."""

from __future__ import annotations

import numpy as np
import pytest

from rsg.core.items import SlotState
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.counts import CountReader
from rsg.perception.hud.icons import IconLibrary
from rsg.perception.hud.slots import HIGHLIGHT_ALPHA, detect_durability
from rsg.perception.hud.sprites import Interval, sample_centres
from rsg.perception.hud.synth import draw_item, draw_stack_overlay
from rsg.perception.text import BitmapFont
from rsg.perception.text.render import fill

SLOT_BG = (139, 139, 139)
X, Y = 40, 30  # item top-left (GUI units)


def slot_frame(scale: int) -> np.ndarray:
    px = np.zeros((200 * scale, 200 * scale, 3), np.uint8)
    px[...] = SLOT_BG[::-1]
    return px


@pytest.mark.parametrize("scale", [1, 2, 3, 4])
def test_counts_round_trip(scale: int, font: BitmapFont, library: IconLibrary) -> None:
    reader = CountReader(font)
    rng = np.random.default_rng(scale)
    items = [t for t in library.templates() if not t.approximate]
    for count in list(range(2, 65)):
        px = slot_frame(scale)
        t = items[int(rng.integers(len(items)))]
        draw_item(px, t.rgba, X, Y, scale)
        draw_stack_overlay(px, font, X, Y, scale, count)
        r = reader.read(px, X, Y, scale)
        assert r.count == count, (count, t.item)
        assert r.mask.any() and not r.suspicious


def test_count_one_is_not_drawn_and_not_suspicious(font: BitmapFont, library: IconLibrary) -> None:
    reader = CountReader(font)
    px = slot_frame(2)
    draw_item(px, library.get("minecraft:ender_pearl").rgba, X, Y, 2)  # type: ignore[union-attr]
    r = reader.read(px, X, Y, 2)
    assert r.count is None and not r.suspicious


def _read(ctx: HudGuiContext, px: np.ndarray, scale: int, hover: bool | None = False):
    return ctx.slots.read(px, X, Y, scale, Interval.solid(16, 16, SLOT_BG), hover=hover)


@pytest.mark.parametrize("scale", [2, 3])
def test_slot_states(scale: int, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    px = slot_frame(scale)
    a = _read(ctx, px, scale)
    assert a.reading.state is SlotState.EMPTY and a.reading.confidence == 1.0
    draw_item(px, library.get("minecraft:iron_pickaxe").rgba, X, Y, scale)  # type: ignore[union-attr]
    a = _read(ctx, px, scale)
    assert a.reading.state is SlotState.STACK and a.reading.stack.item == "minecraft:iron_pickaxe" and a.reading.stack.count == 1  # type: ignore[union-attr]
    px = slot_frame(scale)
    draw_item(px, library.get("minecraft:ender_pearl").rgba, X, Y, scale)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, scale, 16)
    a = _read(ctx, px, scale)
    assert (a.reading.stack.item, a.reading.stack.count) == ("minecraft:ender_pearl", 16)  # type: ignore[union-attr]


def test_unrecognised_and_occluded_slots_are_unknown(ctx: HudGuiContext, library: IconLibrary) -> None:
    from rsg.perception.hud.synth import SyntheticHudAssets

    px = slot_frame(2)
    draw_item(px, SyntheticHudAssets(seed=4242).texture("item/flint").astype(np.float32), X, Y, 2)  # type: ignore[union-attr]
    assert _read(ctx, px, 2).reading.state is SlotState.UNKNOWN
    px = slot_frame(2)
    draw_item(px, library.get("minecraft:bread").rgba, X, Y, 2)  # type: ignore[union-attr]
    fill(px, X, Y, X + 16, Y + 8, (20, 160, 20), 1.0, scale=2)  # half the slot hidden
    assert _read(ctx, px, 2).reading.state is SlotState.UNKNOWN
    # off the frame edge
    a = ctx.slots.read(px, 1000, 1000, 2, Interval.solid(16, 16, SLOT_BG))
    assert a.reading.state is SlotState.UNKNOWN


def test_damaged_count_never_becomes_count_one(ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    px = slot_frame(2)
    draw_item(px, library.get("minecraft:ender_pearl").rgba, X, Y, 2)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, 2, 12)
    # knock out a few shadow pixels of the digits: the count no longer verifies
    sub = px[(Y + 10) * 2 : (Y + 17) * 2, (X + 4) * 2 : (X + 17) * 2]
    sub[(sub == 63).all(axis=-1)] = (200, 10, 10)
    a = _read(ctx, px, 2)
    assert a.reading.state is SlotState.UNKNOWN
    assert a.reading.stack is None


@pytest.mark.parametrize("scale", [2, 3])
def test_hover_highlight(scale: int, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    px = slot_frame(scale)
    draw_item(px, library.get("minecraft:bread").rgba, X, Y, scale)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, scale, 7)
    fill(px, X, Y, X + 16, Y + 16, (255, 255, 255), HIGHLIGHT_ALPHA, scale=scale)
    assert _read(ctx, px, scale, hover=False).reading.state is SlotState.UNKNOWN
    for hover in (True, None):
        a = _read(ctx, px, scale, hover=hover)
        assert (a.reading.stack.item, a.reading.stack.count) == ("minecraft:bread", 7)  # type: ignore[union-attr]
        assert a.highlighted
    empty = slot_frame(scale)
    fill(empty, X, Y, X + 16, Y + 16, (255, 255, 255), HIGHLIGHT_ALPHA, scale=scale)
    assert _read(ctx, empty, scale, hover=None).reading.state is SlotState.EMPTY


@pytest.mark.parametrize("remaining", [0.95, 0.6, 0.3, 0.1])
def test_durability_bar(remaining: float, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    px = slot_frame(2)
    draw_item(px, library.get("minecraft:iron_pickaxe").rgba, X, Y, 2)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, 2, 1, durability=remaining)
    a = _read(ctx, px, 2)
    assert a.reading.stack.item == "minecraft:iron_pickaxe"  # type: ignore[union-attr]
    assert a.durability is not None and abs(a.durability.remaining - remaining) <= 0.08
    assert detect_durability(sample_centres(slot_frame(2), X, Y, 16, 16, 2)) is None
