"""Slot-read regressions from the overnight primitives run (1.16.1, Retina, GUI scale 3).

* Empty armour slots (5-8) and the empty offhand slot (45) of the inventory screen read
  UNKNOWN: the client draws a silhouette there while the slot is empty
  (``item/empty_armor_slot_{helmet,chestplate,leggings,boots,shield}``), and the reader only
  knew the plain slot colour. ``motor.gui.read_full_inventory`` therefore always failed with
  "5 slots unreadable" although every item count matched the oracle.
* Shears were not in the icon vocabulary, so hotbar slot 2 (HUD) and inventory slot 13 read
  UNKNOWN and ``motor.items.select`` reported ``motor.item_missing``.

Synthetic scenes use :class:`SyntheticHudAssets` (invented silhouettes and icons, no Mojang
pixels). The jar-backed tests at the end draw the same scenes from the user's own jar at test
time and skip without it.
"""

from __future__ import annotations

import os
from typing import Any, Callable

import numpy as np
import pytest

from rsg.core.items import SlotState
from rsg.core.observation import Frame, ScreenType
from rsg.core.stamp import Stamp
from rsg.perception.gui import synth as gs
from rsg.perception.gui.layouts import ARMOR_EMPTY_SPRITES, OFFHAND_EMPTY_SPRITE, ContainerLayout, GuiLayout, inventory_layout
from rsg.perception.gui.screen import CURSOR_META_KEY, ScreenReader
from rsg.perception.gui.source import ScreenSource
from rsg.perception.hud.calibration import HudGuiCalibration
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import ROUTE_ITEMS, IconLibrary, ItemSpec, default_vocabulary
from rsg.perception.hud.layout import HudLayout
from rsg.perception.hud.reader import HudReader
from rsg.perception.hud.synth import EMPTY_SLOT_PREFIX, HudScene, SyntheticHudAssets, blit, render_hud
from rsg.perception.overlay.synth import scene
from rsg.perception.text import BitmapFont, LangLexicon

GUI = GuiLayout()
INV = GUI.container(ScreenType.INVENTORY)
assert INV is not None
SILHOUETTE_SLOTS = (5, 6, 7, 8, 45)


def inv_origin(scale: int, size: tuple[int, int] = (1280, 720)) -> tuple[int, int]:
    sw, sh = -(-size[0] // scale), -(-size[1] // scale)
    return (sw - INV.bg_w) // 2, (sh - INV.bg_h) // 2


class _WithoutSilhouettes:
    """A texture source that lacks the empty-slot sprites (an older or partial asset source)."""

    def __init__(self, inner: SyntheticHudAssets) -> None:
        self.inner = inner

    def texture(self, path: str) -> np.ndarray | None:
        return None if path.split("/")[-1].startswith(EMPTY_SLOT_PREFIX) else self.inner.texture(path)

    def model(self, name: str) -> dict[str, Any] | None:
        return self.inner.model(name)

    def describe(self) -> str:
        return "no-silhouettes:" + self.inner.describe()


# -- layout ------------------------------------------------------------------------------------------------------------


def test_inventory_layout_names_the_vanilla_empty_slot_sprites() -> None:
    sprites = {sl.id: sl.empty_sprite for sl in INV.slots if sl.empty_sprite is not None}
    assert sprites == {5: ARMOR_EMPTY_SPRITES[0], 6: ARMOR_EMPTY_SPRITES[1], 7: ARMOR_EMPTY_SPRITES[2], 8: ARMOR_EMPTY_SPRITES[3], 45: OFFHAND_EMPTY_SPRITE}
    assert ARMOR_EMPTY_SPRITES == tuple(f"item/empty_armor_slot_{p}" for p in ("helmet", "chestplate", "leggings", "boots"))
    assert OFFHAND_EMPTY_SPRITE == "item/empty_armor_slot_shield"
    for lay in GUI.containers:  # only the player's own inventory screen shows them
        if lay.screen is not ScreenType.INVENTORY:
            assert all(sl.empty_sprite is None for sl in lay.slots)


# -- empty armour / offhand slots ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3, 4])
def test_empty_armour_and_offhand_slots_read_empty(scale: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """Live: overnight/prim/frames/inv_open_0..4.png, slots 5-8 and 45 read UNKNOWN (conf 0.0)."""
    contents = {36: ("iron_pickaxe", 1), 37: ("bread", 5), 41: ("cobblestone", 32), 20: ("apple", 2)}
    frame = make_frame(lambda px, s: gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, contents), scale)
    p = ScreenReader(ctx).read(frame)
    st = p.to_state()
    assert st.screen is ScreenType.INVENTORY
    unknown = sorted(k for k, r in st.slots.items() if r.state is SlotState.UNKNOWN)
    assert unknown == []  # read_full_inventory: no "slots unreadable"
    for sid in SILHOUETTE_SLOTS:
        assert st.slots[sid].state is SlotState.EMPTY, (sid, p.container.slots[sid].detail if p.container else None)
        assert st.slots[sid].confidence >= 0.9
        assert p.container is not None and "silhouette" in p.container.slots[sid].detail
    for sid, (item, n) in contents.items():
        assert st.slots[sid].stack is not None and (st.slots[sid].stack.item, st.slots[sid].stack.count) == (f"minecraft:{item}", n)


@pytest.mark.parametrize("scale", [2, 3])
def test_items_in_armour_and_offhand_slots_replace_the_silhouette(scale: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    contents = {5: ("iron_helmet", 1), 6: ("iron_chestplate", 1), 8: ("golden_boots", 1), 45: ("bread", 3)}
    frame = make_frame(lambda px, s: gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, contents), scale)
    st = ScreenReader(ctx).read(frame).to_state()
    for sid, (item, n) in contents.items():
        r = st.slots[sid]
        assert r.state is SlotState.STACK and r.stack is not None, (sid, r)
        assert (r.stack.item, r.stack.count) == (f"minecraft:{item}", n)
    assert st.slots[7].state is SlotState.EMPTY  # leggings slot still empty: silhouette


@pytest.mark.parametrize("scale", [2, 3])
def test_hovered_empty_armour_slot(scale: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """The hover highlight is drawn over the silhouette; the cursor is then known to be empty."""
    ox, oy = inv_origin(scale)
    sl = INV.slot(6)
    assert sl is not None
    mx, my = ox + sl.x + 8, oy + sl.y + 8
    meta = {CURSOR_META_KEY: (mx * scale + scale // 2, my * scale + scale // 2)}
    frame = make_frame(lambda px, s: gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, {36: ("bread", 2)}, hovered=6, cursor=(None, (mx, my))), scale, meta=meta)
    p = ScreenReader(ctx).read(frame)
    st = p.to_state()
    assert p.container is not None and p.container.hovered == 6
    assert st.slots[6].state is SlotState.EMPTY and p.container.slots[6].highlighted
    assert st.cursor is not None and st.cursor.state is SlotState.EMPTY
    assert all(st.slots[s].state is SlotState.EMPTY for s in SILHOUETTE_SLOTS)


def test_silhouette_in_the_wrong_slot_stays_unknown(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """Only the slot's own sprite counts as empty: a helmet outline in the boots slot or in a
    main-inventory slot is not explained, so those slots stay UNKNOWN (never empty)."""
    scale = 2
    ox, oy = inv_origin(scale)
    helmet = assets.texture(ARMOR_EMPTY_SPRITES[0])
    assert helmet is not None and helmet[..., 3].any()

    def draw(px: np.ndarray, s: int) -> None:
        gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, {}, empty_sprites=False)
        for sid in (5, 8, 9):
            sl = INV.slot(sid)
            assert sl is not None
            blit(px, helmet, ox + sl.x, oy + sl.y, s)

    st = ScreenReader(ctx).read(make_frame(draw, scale)).to_state()
    assert st.slots[5].state is SlotState.EMPTY  # its own silhouette
    assert st.slots[8].state is SlotState.UNKNOWN  # boots slot showing the helmet outline
    assert st.slots[9].state is SlotState.UNKNOWN  # a plain slot never shows a silhouette


def test_without_the_silhouette_textures_the_slots_stay_unknown(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """Fail closed: a texture source without the sprites cannot explain the outline."""
    blind = HudGuiContext(font, _WithoutSilhouettes(assets), lexicon=lexicon, library=library)
    frame = make_frame(lambda px, s: gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, {36: ("bread", 2)}), 2)
    st = ScreenReader(blind).read(frame).to_state()
    assert st.screen is ScreenType.INVENTORY
    assert all(st.slots[s].state is SlotState.UNKNOWN for s in SILHOUETTE_SLOTS)
    assert st.slots[36].stack is not None and st.slots[36].stack.count == 2


def test_stale_layout_without_sprite_fields_falls_back_to_the_defaults(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """A calibration record saved before ``SlotGeom.empty_sprite`` existed still reads the silhouettes."""
    old_inv = inventory_layout()
    stale_inv = old_inv.model_copy(update={"slots": tuple(sl.model_copy(update={"empty_sprite": None}) for sl in old_inv.slots)})
    containers = tuple(stale_inv if c.screen is ScreenType.INVENTORY else c for c in GUI.containers)
    stale = HudGuiCalibration.default().model_copy(update={"gui": GUI.model_copy(update={"containers": containers})})
    assert all(sl.empty_sprite is None for sl in stale.gui.container(ScreenType.INVENTORY).slots)  # type: ignore[union-attr]
    c = HudGuiContext(font, assets, lexicon=lexicon, library=library, hud_gui=stale)
    frame = make_frame(lambda px, s: gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, {}), 3)
    st = ScreenReader(c).read(frame).to_state()
    assert all(st.slots[s].state is SlotState.EMPTY for s in SILHOUETTE_SLOTS)


def test_screen_source_reports_no_unreadable_slots(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str]) -> None:
    """What read_full_inventory consumes: every player slot of the inventory screen is read."""
    from rsg.worldmodel import SCREEN_PLAYER_SLOTS

    px = scene(2880, 1744, seed=3, kind="noise")
    gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, 3, {12: ("flint_and_steel", 1), 20: ("apple", 2), 44: ("oak_log", 3)})
    r = ScreenSource(ctx).read_frame(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=3), Stamp(wall=0.0))
    st = r.value
    assert st is not None and st.screen is ScreenType.INVENTORY
    ids = set(SCREEN_PLAYER_SLOTS[ScreenType.INVENTORY])
    assert set(SILHOUETTE_SLOTS) <= ids <= set(st.slots)
    assert [k for k in sorted(ids) if st.slots[k].state is SlotState.UNKNOWN] == []


# -- shears ----------------------------------------------------------------------------------------------------------------


def test_shears_in_the_vocabulary(library: IconLibrary) -> None:
    assert "minecraft:shears" in ROUTE_ITEMS
    assert ItemSpec(item="minecraft:shears") in default_vocabulary()
    t = library.get("minecraft:shears")
    assert t is not None and t.glint  # enchantable (Efficiency / Unbreaking / Silk Touch): glint interval


@pytest.mark.parametrize("scale", [2, 3])
def test_shears_in_the_hotbar(scale: int, ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary) -> None:
    """Live: overnight/frames/hud_flint.png, hotbar slot 2 (shears x1) read UNKNOWN next to flint_and_steel."""
    sc = HudScene(hotbar=[("bread", 3), ("flint_and_steel", 1), ("shears", 1)] + [None] * 6, selected=0)
    px = scene(1280, 720, seed=5, kind="noise")
    render_hud(px, assets, library, sc, scale)
    hb = HudReader(ctx).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale)).to_state().hotbar
    got = [(r.stack.item, r.stack.count) if r.stack is not None else r.state.value for r in hb[:4]]
    assert got == [("minecraft:bread", 3), ("minecraft:flint_and_steel", 1), ("minecraft:shears", 1), "empty"]


def test_shears_in_the_inventory_screen(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    """Live: selectinv trial 6 (shears in main slot 13) failed with motor.item_missing."""
    frame = make_frame(lambda px, s: gs.render_container(px, assets, library, font, lang, ScreenType.INVENTORY, s, {36: ("bread", 3), 13: ("shears", 1)}), 3)
    st = ScreenReader(ctx).read(frame).to_state()
    r = st.slots[13]
    assert r.stack is not None and (r.stack.item, r.stack.count) == ("minecraft:shears", 1)


# -- the same scenes from the user's jar ---------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def jar_parts():
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs RSG__PATHS__CLIENT_JAR_PATH (the user's 1.16.1 client jar)")
    from rsg.perception.hud.textures import require_jar_textures

    tex = require_jar_textures(jar)
    return tex, BitmapFont.from_assets(tex.assets), tex.assets.lang()


JAR_VOCAB = [ItemSpec(item=f"minecraft:{n}") for n in ("bread", "flint_and_steel", "shears", "iron_pickaxe", "apple", "stick")]


def test_jar_silhouettes_are_opaque_outlines(jar_parts) -> None:
    tex, _, _ = jar_parts
    for path in (*ARMOR_EMPTY_SPRITES, OFFHAND_EMPTY_SPRITE):
        t = tex.texture(path)
        assert t is not None and t.shape == (16, 16, 4), path
        a = t[..., 3]
        assert 10 <= int((a > 0).sum()) <= 80 and set(np.unique(a)) <= {0, 255}, path


@pytest.mark.parametrize("scale", [2, 3])
def test_jar_inventory_empty_slots_and_shears(scale: int, jar_parts) -> None:
    tex, font, lang = jar_parts
    ctx = HudGuiContext(font, tex, lexicon=LangLexicon(lang), vocabulary=JAR_VOCAB)
    px = scene(2880, 1744, seed=8, kind="noise")
    contents = {36: ("iron_pickaxe", 1), 37: ("bread", 5), 12: ("flint_and_steel", 1), 13: ("shears", 1), 20: ("apple", 2)}
    gs.render_container(px, tex, ctx.library, font, lang, ScreenType.INVENTORY, scale, contents)  # type: ignore[arg-type]
    st = ScreenReader(ctx).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale)).to_state()
    assert st.screen is ScreenType.INVENTORY
    assert [k for k, r in st.slots.items() if r.state is SlotState.UNKNOWN] == []
    assert all(st.slots[s].state is SlotState.EMPTY for s in SILHOUETTE_SLOTS)
    for sid, (item, n) in contents.items():
        assert st.slots[sid].stack is not None and (st.slots[sid].stack.item, st.slots[sid].stack.count) == (f"minecraft:{item}", n)


def test_jar_hotbar_shears(jar_parts) -> None:
    tex, font, lang = jar_parts
    ctx = HudGuiContext(font, tex, lexicon=LangLexicon(lang), vocabulary=JAR_VOCAB)
    px = scene(2880, 1744, seed=9, kind="noise")
    sc = HudScene(hotbar=[("bread", 3), ("flint_and_steel", 1), ("shears", 1)] + [None] * 6)
    render_hud(px, tex, ctx.library, sc, 3, layout=HudLayout(), font=font)
    hb = HudReader(ctx).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=3)).to_state().hotbar
    assert hb[2].stack is not None and hb[2].stack.item == "minecraft:shears"
