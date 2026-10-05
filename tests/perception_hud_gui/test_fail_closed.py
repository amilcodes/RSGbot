"""Fail-closed regressions: values that a frame cannot vouch for read unknown, never wrong.

Covers the armour row under a chat line, damaged leading count digits, toasts over the
effect boxes, glinted potions and their duration family, dark icons behind the
translucent hotbar, icon-library changes reaching the slot caches, and the
uncalibrated-layout status cap.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import pytest

from rsg.core.items import SlotState
from rsg.core.knowledge import Fact, FactBase, FactStatus
from rsg.core.observation import Frame, GameText, ReadingStatus
from rsg.core.stamp import Stamp
from rsg.perception.gui.containers import potion_variant_from_tooltip
from rsg.perception.hud.calibration import HudGuiCalibration
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.counts import FALLBACK_MAX_STACK, MAX_STACK_FACT_ID, CountReader, max_stack_from_facts
from rsg.perception.hud.icons import AMBIGUOUS_VARIANT_CONFIDENCE, IconLibrary, glint_capable
from rsg.perception.hud.reader import HudReader
from rsg.perception.hud.source import HudSource
from rsg.perception.hud.sprites import Interval
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, draw_item, draw_stack_overlay, glint_layer, render_hud, render_toast
from rsg.perception.overlay.synth import render_chat
from rsg.perception.text import BitmapFont, LangLexicon
from rsg.perception.text.render import fill

CHAT_RIGHT = 2 + 320 + 4  # chat background right edge (GUI units) at the default chat width


def _fact(fid: str, value: object, unit: str = "ticks") -> Fact:
    return Fact(id=fid, title=fid, value=value, unit=unit, version="1.16.1", source_url="https://minecraft.wiki/w/Potion", status=FactStatus.CITED)


# -- armour under the chat line ------------------------------------------------------------------------------------


def _chat_box(alpha: float) -> Callable[[np.ndarray, int], None]:
    def draw(px: np.ndarray, s: int) -> None:
        sh = px.shape[0] // s
        fill(px, 0, sh - 49, CHAT_RIGHT, sh - 40, (0, 0, 0), alpha, scale=s)

    return draw


@pytest.mark.parametrize("alpha", [0.5, 0.3, 0.12])
def test_armour_is_read_through_a_chat_background(alpha: float, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    def draw(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, HudScene(armor=8, health=20), s)
        _chat_box(alpha)(px, s)

    p = HudReader(ctx).read(make_frame(draw, 2))
    st = p.to_state()
    assert st.health == 20.0 and st.armor == 8, p.armor


def test_hidden_armour_row_under_chat_is_unknown_not_zero(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    # no armour, nothing over the row, a scene that shows the band: 0
    st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(armor=0), s), 2)).to_state()
    assert st.armor == 0
    # no armour, a chat line over the row: nothing proves the row is undrawn
    for alpha in (0.5, 0.3):
        def draw(px: np.ndarray, s: int, a: float = alpha) -> None:
            render_hud(px, assets, library, HudScene(armor=0), s)
            _chat_box(a)(px, s)

        assert reader.read(make_frame(draw, 2)).to_state().armor is None

    # a long chat message whose text runs over the armour icons: unknown, never 0
    long_msg = "W" * 70

    def chat_over(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, HudScene(armor=8), s)
        render_chat(px, font, s, [long_msg])

    st = reader.read(make_frame(chat_over, 2)).to_state()
    assert st.armor in (8, None)


@pytest.mark.parametrize("kind", ["bright", "noise", "gradient", "dark"])
def test_armour_under_chat_is_never_wrong(kind: str, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    """Over a bright scene a darkened empty slot can look like a darkened full icon: unknown, never inflated."""
    reader = HudReader(ctx)
    for armor in (0, 7, 14):
        for alpha in (0.1, 0.25, 0.4):
            def draw(px: np.ndarray, s: int, a: float = alpha, n: int = armor) -> None:
                render_hud(px, assets, library, HudScene(armor=n), s)
                _chat_box(a)(px, s)

            for scale in (2, 3):
                st = reader.read(make_frame(draw, scale, kind=kind, seed=armor)).to_state()
                assert st.armor in (armor, None), (armor, alpha, scale, st.armor)
                if armor == 0:
                    assert st.armor is None  # under a chat line nothing proves the row is undrawn


def test_armour_needs_a_verified_heart_row_count(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    def draw(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, HudScene(armor=6, health=11), s)
        sw, sh = px.shape[1] // s, px.shape[0] // s
        fill(px, sw // 2 - 91 + 30, sh - 41, sw // 2 - 91 + 50, sh - 28, (30, 200, 30), 1.0, scale=s)  # hide two hearts

    st = HudReader(ctx).read(make_frame(draw, 2)).to_state()
    assert st.health is None and st.armor is None


# -- counts --------------------------------------------------------------------------------------------------------

SLOT_BG = (139, 139, 139)
X, Y = 40, 30


def _slot(scale: int) -> np.ndarray:
    px = np.zeros((200 * scale, 200 * scale, 3), np.uint8)
    px[...] = SLOT_BG[::-1]
    return px


@pytest.mark.parametrize("item,count", [("cobblestone", 64), ("cobblestone", 16), ("oak_log", 48), ("oak_log", 12), ("ender_pearl", 16), ("bread", 34)])
def test_damaged_leading_digit_never_reads_as_the_trailing_digit(item: str, count: int, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    text = str(count)
    lead_w = font.text_width(text[0])
    x_lead = X + 17 - font.text_width(text)  # GUI column of the leading digit
    bg = Interval.solid(16, 16, SLOT_BG)
    for dx in range(0, lead_w - 1):
        for dy in range(0, 5):
            px = _slot(2)
            draw_item(px, library.get(f"minecraft:{item}").rgba, X, Y, 2)  # type: ignore[union-attr]
            draw_stack_overlay(px, font, X, Y, 2, count)
            fill(px, x_lead + dx, Y + 9 + dy, x_lead + dx + 1, Y + 9 + dy + 3, (90, 40, 140), 1.0, scale=2)  # a 1 x 3 patch
            a = ctx.slots.read(px, X, Y, 2, bg)
            if a.reading.state is SlotState.STACK:
                assert a.reading.stack is not None and a.reading.stack.count == count, (dx, dy, a.reading)


@pytest.mark.parametrize("item", ["cobblestone", "oak_log", "obsidian", "bread"])
def test_erased_leading_digit_over_the_icon_is_unknown(item: str, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    """A tens digit painted out where the icon has pixels: the one-digit remainder is not believed.

    (Where the icon is transparent under the tens cell, an erasure to the exact slot colour is
    pixel-identical to a genuine one-digit stack and cannot be told apart from one frame.)
    """
    t = library.get(f"minecraft:{item}")
    assert t is not None
    bg = Interval.solid(16, 16, SLOT_BG)
    for count in (64, 16, 48, 12, 34, 25):
        text = str(count)
        xl = X + 17 - font.text_width(text)
        lw = font.text_width(text[0])
        if not (t.rgba[9:16, xl - X : xl - X + lw, 3] > 127).any():
            continue
        px = _slot(2)
        draw_item(px, t.rgba, X, Y, 2)
        draw_stack_overlay(px, font, X, Y, 2, count)
        fill(px, xl, Y + 9, xl + lw, Y + 17, SLOT_BG, 1.0, scale=2)
        a = ctx.slots.read(px, X, Y, 2, bg)
        assert a.reading.state is not SlotState.STACK or (a.reading.stack is not None and a.reading.stack.count == count), (item, count, a.reading)


def test_count_reader_residue_check(font: BitmapFont, library: IconLibrary) -> None:
    reader = CountReader(font)
    px = _slot(2)
    draw_item(px, library.get("minecraft:ender_pearl").rgba, X, Y, 2)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, 2, 14)
    # erase the leading digit's ink but leave one white pixel and its shadow partner
    x_lead = X + 17 - font.text_width("14")
    bitmap = font.text_bitmap("1").astype(bool)
    ys, xs = np.nonzero(bitmap)
    pad = np.pad(bitmap, ((0, 1), (0, 1)))
    keep = next((int(y), int(x)) for y, x in zip(ys, xs) if not pad[y + 1, x + 1] and y < 6)
    for yy, xx in zip(ys, xs):
        if (int(yy), int(xx)) == keep:
            continue
        fill(px, x_lead + xx, Y + 9 + yy, x_lead + xx + 1, Y + 9 + yy + 1, (90, 40, 140), 1.0, scale=2)
    r = reader.read(px, X, Y, 2)
    assert r.count is None and r.suspicious


def test_max_stack_comes_from_facts() -> None:
    assert max_stack_from_facts(None) == FALLBACK_MAX_STACK
    fb = FactBase([_fact(MAX_STACK_FACT_ID, 16, unit="items")])
    assert max_stack_from_facts(fb) == 16


# -- toasts over the effect boxes ------------------------------------------------------------------------------------


@pytest.mark.parametrize("visible,row", [(1.0, 0), (0.45, 0), (1.0, 1)])
def test_toast_over_the_effect_area_is_not_no_effects(visible: float, row: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, make_frame: Callable[..., Frame]) -> None:
    sc = HudScene(effects=[("fire_resistance", 1.0), ("poison", 1.0)])
    reader = HudReader(ctx)
    st = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2)).to_state()
    assert st.effects is not None and len(st.effects) == 2

    def draw(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, sc, s)
        render_toast(px, assets, s, row=row, kind=1, visible=visible, font=font, text="New Recipes")

    p = reader.read(make_frame(draw, 2))
    assert p.to_state().effects is None and p.effects is not None and "toast" in p.effects.detail
    # no effects at all, toast covering the area: still unknown, not ()
    p = reader.read(make_frame(lambda px, s: (render_hud(px, assets, library, HudScene(), s), render_toast(px, assets, s)), 2))
    assert p.to_state().effects is None


def test_effects_need_the_toast_sprites(font: BitmapFont, lexicon: LangLexicon, library: IconLibrary, assets: SyntheticHudAssets, make_frame: Callable[..., Frame]) -> None:
    class NoToasts:
        def texture(self, path: str) -> np.ndarray | None:
            return None if path.endswith("gui/toasts") else assets.texture(path)

        def model(self, name: str):  # noqa: ANN201
            return assets.model(name)

        def describe(self) -> str:
            return "no-toasts"

    ctx = HudGuiContext(font, NoToasts(), lexicon=lexicon, library=library)  # type: ignore[arg-type]
    st = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), 2)).to_state()
    assert st.effects is None


# -- glint and potion variants -------------------------------------------------------------------------------------


@pytest.mark.parametrize("phase", [0.0, 0.3, 0.7])
def test_glinted_fire_resistance_potion_is_recognised_as_a_family(phase: float, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    sc = HudScene(hotbar=[("potion", 1, "fire_resistance"), ("iron_pickaxe", 1)] + [None] * 7, glint={0: phase, 1: phase})
    p = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2, kind="bright"))
    pot, pick = p.hotbar[0], p.hotbar[1]
    assert pot.reading.stack is not None and pot.reading.stack.item == "minecraft:potion" and pot.reading.stack.variant == "fire_resistance"
    # the icon cannot tell 3:00 from 8:00: below the world model's slot floor, the family recorded
    assert pot.reading.confidence <= AMBIGUOUS_VARIANT_CONFIDENCE
    assert pot.match.family == ("fire_resistance", "long_fire_resistance")
    assert pick.reading.stack is not None and pick.reading.stack.item == "minecraft:iron_pickaxe" and pick.reading.confidence > 0.8


def test_glint_capability() -> None:
    assert glint_capable("minecraft:potion", "fire_resistance") and glint_capable("minecraft:iron_boots")
    assert not glint_capable("minecraft:potion", "water") and not glint_capable("minecraft:ender_pearl")
    assert glint_layer(0.2).max() <= 168


def test_potion_variant_from_tooltip(lexicon: LangLexicon, lang: dict[str, str]) -> None:
    name = lang["effect.minecraft.fire_resistance"]
    facts = FactBase([_fact("potion.fire_resistance.duration_ticks", 3600), _fact("potion.long_fire_resistance.duration_ticks", 9600)])
    lines = [GameText(text=lang["item.minecraft.potion.effect.fire_resistance"], source="tooltip"), GameText(text=f"{name} (8:00)", source="tooltip")]
    assert potion_variant_from_tooltip(lines, lexicon, facts) == "long_fire_resistance"
    assert potion_variant_from_tooltip([f"{name} (3:00)"], lexicon, facts) == "fire_resistance"
    assert potion_variant_from_tooltip([f"{name} (2:00)"], lexicon, facts) is None  # no variant lasts 2:00
    assert potion_variant_from_tooltip([f"{name} (8:00)"], lexicon, None) is None  # no facts: fail closed
    assert potion_variant_from_tooltip([f"{name} (8:00)"], lexicon, FactBase([])) is None
    assert potion_variant_from_tooltip(["Something else (8:00)"], lexicon, facts) is None


# -- dark icons behind the translucent hotbar ---------------------------------------------------------------------


def test_empty_hotbar_slot_over_a_dark_scene_is_below_the_slot_floor(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    reader = HudReader(ctx)
    dark = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), 2, kind="dark"))
    for a in dark.hotbar:
        assert a.reading.state in (SlotState.EMPTY, SlotState.UNKNOWN)
        assert a.reading.confidence < 0.6
    bright = reader.read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(), s), 2, kind="bright"))
    assert all(a.reading.state is SlotState.EMPTY and a.reading.confidence >= 0.6 for a in bright.hotbar)

    # a dark icon the vocabulary does not know, over a dark scene: never an empty slot the model would believe
    unknown_dark = np.zeros((16, 16, 4), np.float32)
    unknown_dark[2:14, 2:14] = (30, 26, 34, 255)
    unknown_dark[5:9, 5:9, :3] = (12, 10, 14)

    def draw(px: np.ndarray, s: int) -> None:
        render_hud(px, assets, library, HudScene(), s)
        sw, sh = px.shape[1] // s, px.shape[0] // s
        draw_item(px, unknown_dark, sw // 2 - 91 + 3 + 3 * 20, sh - 19, s)

    a = reader.read(make_frame(draw, 2, kind="dark")).hotbar[3]
    assert a.reading.state is not SlotState.STACK
    assert a.reading.state is SlotState.UNKNOWN or a.reading.confidence < 0.6


def test_dark_route_blocks_are_in_the_vocabulary(library: IconLibrary) -> None:
    for b in ("blackstone", "basalt", "soul_soil", "crying_obsidian", "magma_block"):
        assert library.get(f"minecraft:{b}") is not None, b


# -- caches follow the icon library ---------------------------------------------------------------------------------


def test_slot_cache_is_invalidated_by_a_capture(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon) -> None:
    from rsg.perception.hud.synth import make_library

    lib = make_library(assets)
    ctx = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    novel = SyntheticHudAssets(seed=4242).texture("item/flint").astype(np.float32)  # type: ignore[union-attr]
    px = _slot(2)
    draw_item(px, novel, X, Y, 2)
    bg = Interval.solid(16, 16, SLOT_BG)
    assert ctx.slots.read(px, X, Y, 2, bg).reading.state is SlotState.UNKNOWN
    v0 = lib.version
    lib.capture("minecraft:flint", novel[..., :3], novel[..., 3] > 127)
    assert lib.version > v0
    a = ctx.slots.read(px, X, Y, 2, bg)
    assert a.reading.state is SlotState.STACK and a.reading.stack is not None and a.reading.stack.item == "minecraft:flint"


# -- uncalibrated layout -------------------------------------------------------------------------------------------


def test_hud_source_caps_status_until_the_layout_is_validated(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    frame = make_frame(lambda px, s: render_hud(px, assets, library, HudScene(health=9), s), 2)
    r = HudSource(HudGuiContext(font, assets, lexicon=lexicon, library=library)).read_frame(frame, Stamp(tick=1))
    assert r.status is ReadingStatus.LOW_CONFIDENCE and r.detail is not None and "uncalibrated layout" in r.detail
    assert r.value is not None and r.value.health == 9.0
    cal = HudGuiCalibration(is_default=False, validated_refs=("practice:hud-7",))
    assert cal.layout_validated and not HudGuiCalibration().layout_validated
    r = HudSource(HudGuiContext(font, assets, lexicon=lexicon, library=library, hud_gui=cal)).read_frame(frame, Stamp(tick=2))
    assert r.status is ReadingStatus.OK and r.detail is None
