"""Icon coverage found by the icon bench (DEBT P0-1, 2026-10-07).

* **Spent durability bar.** Below 1/26 of its durability a tool's bar has no coloured pixel left,
  only the 13 x 2 black strip; the reader ignored a black-only strip, the strip broke the icon
  match, and F2's wooden pickaxe read UNKNOWN from IGT 725 s to the end of the run (every craft
  then failed). The strip is now tried as a mask, and kept only for a damageable item.
* **Dark single items behind the translucent hotbar** (coal, obsidian, nether brick at count 1)
  read EMPTY at confidence 0.86 over a bright scene: every dark pixel lies inside the translucent
  slot's background interval. The full match now decides when dark pixels are present.
* **Light icon pixels at count 1** (feather, string): white texels next to grey ones looked like
  a damaged count digit, so the slot read UNKNOWN. They pass when the recognised icon predicts
  every one of them.
* **Vocabulary**: the early game's pickups (flowers, seeds, foods, drops, ores' drops, buckets,
  loot) are in the default vocabulary.

Synthetic assets only (no Mojang content). The opt-in tests at the end run the bench on the
user's jar and on labelled real frames.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pytest

from rsg.core.items import SlotReading, SlotState
from rsg.core.observation import Frame
from rsg.perception.hud import icon_bench as ib
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import ROUTE_ITEMS, IconKind, IconLibrary, ItemSpec, ItemTemplate, damageable, default_vocabulary
from rsg.perception.hud.reader import HudReader
from rsg.perception.hud.slots import HIGHLIGHT_ALPHA, detect_spent_bar
from rsg.perception.hud.sprites import Interval, sample_centres
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, draw_item, draw_stack_overlay, render_hud
from rsg.perception.overlay.synth import scene
from rsg.perception.text import BitmapFont, LangLexicon
from rsg.perception.text.render import fill

SLOT_BG = (139, 139, 139)
X, Y = 40, 30
REPO = Path(__file__).resolve().parents[2]


def slot_frame(scale: int) -> np.ndarray:
    px = np.zeros((200 * scale, 200 * scale, 3), np.uint8)
    px[...] = SLOT_BG[::-1]
    return px


def _read(ctx: HudGuiContext, px: np.ndarray, scale: int, hover: bool | None = False):
    return ctx.slots.read(px, X, Y, scale, Interval.solid(16, 16, SLOT_BG), hover=hover)


# -- the spent durability bar ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
@pytest.mark.parametrize("item", ["minecraft:iron_pickaxe", "minecraft:wooden_pickaxe", "minecraft:stone_axe"])
def test_a_spent_durability_bar_still_names_the_tool(scale: int, item: str, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    px = slot_frame(scale)
    draw_item(px, library.get(item).rgba, X, Y, scale)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, scale, 1, durability=0.0)  # round(13 * remaining) == 0: black only
    assert detect_spent_bar(sample_centres(px, X, Y, 16, 16, scale)) is not None
    a = _read(ctx, px, scale)
    assert a.reading.stack is not None and (a.reading.stack.item, a.reading.stack.count) == (item, 1), a.detail
    assert a.durability is not None and a.durability.width == 0 and a.durability.remaining == 0.0


def test_a_spent_bar_under_the_hover_highlight(ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    px = slot_frame(2)
    draw_item(px, library.get("minecraft:wooden_pickaxe").rgba, X, Y, 2)  # type: ignore[union-attr]
    draw_stack_overlay(px, font, X, Y, 2, 1, durability=0.0)
    fill(px, X, Y, X + 16, Y + 16, (255, 255, 255), HIGHLIGHT_ALPHA, scale=2)  # drawn over the overlay too
    a = _read(ctx, px, 2, hover=None)
    assert a.reading.stack is not None and a.reading.stack.item == "minecraft:wooden_pickaxe" and a.highlighted, a.detail


def test_a_black_strip_never_names_an_item_without_durability(ctx: HudGuiContext, library: IconLibrary) -> None:
    """Only damageable items show a bar: a black strip over bread is not a spent bar."""
    assert not damageable("minecraft:bread") and damageable("minecraft:wooden_pickaxe") and damageable("minecraft:shears")
    px = slot_frame(2)
    draw_item(px, library.get("minecraft:bread").rgba, X, Y, 2)  # type: ignore[union-attr]
    fill(px, X + 2, Y + 13, X + 15, Y + 15, (0, 0, 0), 1.0, scale=2)
    a = _read(ctx, px, 2)
    assert a.reading.state is SlotState.UNKNOWN


# -- dark single items behind the translucent hotbar -------------------------------------------------------------------


def _dark_template(item: str, seed: int) -> ItemTemplate:
    rng = np.random.default_rng(seed)
    rgba = np.zeros((16, 16, 4), np.float32)
    rgba[3:13, 3:13, :3] = rng.integers(14, 60, size=(10, 10, 3))  # coal-like: dark and textured
    rgba[3:13, 3:13, 3] = 255
    return ItemTemplate(item, None, rgba, IconKind.FLAT)


@pytest.mark.parametrize("scale", [2, 3])
def test_a_single_dark_item_in_the_hotbar_is_not_read_as_empty(scale: int, font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary) -> None:
    lib = IconLibrary([*library.templates(), _dark_template("minecraft:coal", 1), _dark_template("minecraft:obsidian", 2)])
    c = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    sc = HudScene(hotbar=[("bread", 3), ("coal", 1), None, ("obsidian", 1)] + [None] * 5, selected=0)
    for kind in ("gradient", "bright"):
        px = scene(1280, 720, seed=4, kind=kind)
        render_hud(px, assets, lib, sc, scale)
        hb = HudReader(c).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale)).to_state().hotbar
        assert [s.stack.item if s.stack else s.state.value for s in hb[:4]] == ["minecraft:bread", "minecraft:coal", "empty", "minecraft:obsidian"], kind
    # over a dark scene the slot cannot tell a dark icon from the world: never an EMPTY above the slot floor
    px = scene(1280, 720, seed=4, kind="dark")
    render_hud(px, assets, lib, sc, scale)
    hb = HudReader(c).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale)).to_state().hotbar
    for s in (hb[1], hb[3]):
        assert s.state is SlotState.UNKNOWN or s.stack is not None or s.confidence < ib.MIN_CONFIDENCE


# -- light icon pixels at count 1 --------------------------------------------------------------------------------------


def test_light_icon_pixels_at_count_one_are_the_icon(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon) -> None:
    dark = (60, 60, 60)
    rgba = np.zeros((16, 16, 4), np.float32)
    rng = np.random.default_rng(5)
    rgba[2:14, 2:14, :3] = rng.integers(90, 180, size=(12, 12, 3))
    rgba[2:14, 2:14, 3] = 255
    rgba[10:13, 9:12, :3] = 250  # white texels where a count digit would sit ...
    rgba[11:14, 12, :3] = 60  # ... with shadow-grey texels down-right of them
    rgba[13, 10:13, :3] = 60
    c = HudGuiContext(font, assets, lexicon=lexicon, library=IconLibrary([ItemTemplate("minecraft:feather", None, rgba, IconKind.FLAT)]))
    px = np.zeros((120 * 2, 120 * 2, 3), np.uint8)
    px[...] = dark[::-1]
    draw_item(px, rgba, X, Y, 2)
    a = c.slots.read(px, X, Y, 2, Interval.solid(16, 16, dark))
    assert a.reading.stack is not None and (a.reading.stack.item, a.reading.stack.count) == ("minecraft:feather", 1), a.detail
    # the same ink on an icon that does not predict it is still a suspected (damaged) count
    other = rgba.copy()
    other[10:13, 9:12, :3] = 120
    c2 = HudGuiContext(font, assets, lexicon=lexicon, library=IconLibrary([ItemTemplate("minecraft:feather", None, other, IconKind.FLAT)]))
    assert c2.slots.read(px, X, Y, 2, Interval.solid(16, 16, dark)).reading.state is SlotState.UNKNOWN


# -- vocabulary --------------------------------------------------------------------------------------------------------

EARLY_PICKUPS = (
    "granite", "diorite", "andesite", "mossy_cobblestone", "gravel", "flint", "coal", "charcoal", "iron_nugget", "gold_nugget",
    "dandelion", "poppy", "cornflower", "oxeye_daisy", "wheat_seeds", "beetroot_seeds", "pumpkin_seeds", "melon_seeds",
    "oak_sapling", "spruce_sapling", "apple", "sweet_berries", "beef", "rabbit", "cooked_rabbit", "beetroot", "dried_kelp",
    "rotten_flesh", "bone", "string", "spider_eye", "egg", "gunpowder", "redstone", "lapis_lazuli", "diamond", "emerald",
    "bucket", "water_bucket", "lava_bucket", "milk_bucket", "cod_bucket", "white_wool", "black_wool", "sugar_cane", "kelp",
    "golden_pickaxe", "golden_axe", "iron_sword", "wooden_hoe", "paper", "tnt", "enchanted_book", "glowstone_dust",
)


def test_the_vocabulary_covers_the_early_game_pickups() -> None:
    vocab = {s.item for s in default_vocabulary()}
    missing = [n for n in EARLY_PICKUPS if f"minecraft:{n}" not in vocab]
    assert not missing, missing
    assert len(ROUTE_ITEMS) == len(set(ROUTE_ITEMS))


# -- the bench itself --------------------------------------------------------------------------------------------------


def test_bench_scoring_and_labels() -> None:
    stack = SlotReading.of("minecraft:coal", 7)
    assert ib.score(("minecraft:coal", 7), stack) == "ok"
    assert ib.score(("minecraft:coal", 8), stack) == "wrong"
    assert ib.score(("minecraft:charcoal", 7), stack) == "wrong"
    assert ib.score(("minecraft:coal", 7), SlotReading.empty()) == "empty"
    assert ib.score(("minecraft:coal", 7), SlotReading.unknown()) == "unknown"
    assert ib.score(None, SlotReading.empty(confidence=0.5)) == "unknown"  # below the world model's slot floor
    assert ib.score(None, SlotReading.empty()) == "ok"
    assert ib._label("cobblestone:32") == ("minecraft:cobblestone", 32) and ib._label("wooden_pickaxe") == ("minecraft:wooden_pickaxe", 1)
    assert ib._label(None) is None


def test_the_labels_file_is_well_formed() -> None:
    data = json.loads((REPO / "data" / "perception" / "icon_bench_labels.json").read_text(encoding="utf-8"))
    vocab = {s.item for s in default_vocabulary()}
    for e in data["frames"]:
        assert not Path(e["path"]).is_absolute()
        assert "hotbar" in e or "screen" in e
        if "hotbar" in e:
            assert len(e["hotbar"]) == 9
        for v in list(e.get("hotbar", [])) + list(e.get("screen", {}).values()):
            if v not in (None, "skip"):
                item = ib._label(v)
                assert item is not None and item[0] in vocab, v


def test_synthetic_bench_on_synthetic_assets(assets: SyntheticHudAssets) -> None:
    vocab = [ItemSpec(item=f"minecraft:{n}") for n in ("bread", "stick", "iron_pickaxe", "wooden_pickaxe", "flint", "apple", "ender_pearl", "cobblestone", "oak_log", "shears")]
    rep = ib.synthetic_bench(assets, vocabulary=vocab, scales=[2], scenes=["gradient"])
    tot = rep.total("synthetic")
    assert tot.n > 0 and tot.wrong == 0 and tot.empty == 0, rep.table()
    for tool in ("minecraft:iron_pickaxe", "minecraft:wooden_pickaxe", "minecraft:shears"):
        assert rep.tallies["synthetic"][tool].accuracy == 1.0, rep.table()  # every durability, down to the spent bar
    assert "(empty slot)" in rep.tallies["synthetic"]


# -- opt-in: the user's jar and labelled real frames ------------------------------------------------------------------


def _jar() -> str:
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
    return jar


@pytest.mark.untested_integration
def test_jar_icon_bench_synthetic() -> None:
    """Every vocabulary item rendered from the jar at GUI scale 3: never a wrong or empty read; every
    damageable item reads at every durability; each early pickup reads in >= 85% of conditions. Behind the
    translucent hotbar over a dark scene a dark icon is capped below the slot floor (fail-closed, scored
    unknown), and black wool is indistinguishable from a dark world anywhere in the hotbar (see DEBT)."""
    from rsg.core.knowledge import FactBase
    from rsg.perception.hud.icons import vocabulary_from_facts
    from rsg.perception.hud.textures import JarTextureSource

    rep = ib.synthetic_bench(JarTextureSource(_jar()), vocabulary=vocabulary_from_facts(FactBase.load_core()), scales=[3], scenes=["gradient", "dark"])
    tot = rep.total("synthetic")
    assert tot.wrong == 0 and tot.empty == 0, rep.table()
    syn = rep.tallies["synthetic"]
    assert all(t.accuracy == 1.0 for k, t in syn.items() if damageable(k)), rep.table()
    low = {n: syn[f"minecraft:{n}"].accuracy for n in EARLY_PICKUPS if f"minecraft:{n}" in syn and syn[f"minecraft:{n}"].accuracy < 0.85}
    assert set(low) <= {"black_wool"}, low


@pytest.mark.untested_integration
def test_real_frame_icon_bench() -> None:
    """The labelled game frames (RSG_ICON_BENCH_FRAMES = the live evidence root): no wrong reads, and every
    item with a jar-derived template reads in every labelled frame (F2's spent wooden pickaxe included)."""
    root = os.environ.get("RSG_ICON_BENCH_FRAMES")
    if not root:
        pytest.skip("needs RSG_ICON_BENCH_FRAMES (the directory the labelled frames are relative to)")
    _jar()
    from rsg.core.config import Settings
    from rsg.core.knowledge import FactBase

    os.environ.setdefault("RSG__CLIENT__GUI_SCALE", "0")
    rep = ib.real_bench(root, ib.load_labels(REPO / "data" / "perception" / "icon_bench_labels.json"), Settings.load(env=os.environ), facts=FactBase.load_core())
    real = rep.tallies["real"]
    assert rep.total("real").wrong == 0 and rep.total("real").empty == 0, rep.table()
    assert real["minecraft:wooden_pickaxe"].accuracy == 1.0, rep.table()
    special = {"minecraft:white_bed", "minecraft:chest", "minecraft:shield", "(empty slot)"}  # captured templates only (DEBT)
    assert all(t.accuracy == 1.0 for k, t in real.items() if k not in special), rep.table()
