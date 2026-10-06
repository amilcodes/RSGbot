"""3-D block item icons rendered as the 1.16.1 client draws them in GUI slots, and counts reported
independently of icon recognition.

Live regression (2026-10-06, Retina client at GUI scale 3, practice-mod oracle): cobblestone x32
and oak planks x7 read UNKNOWN in the hotbar on 24 / 24 samples while flat sprites (bread, iron
pickaxe) read correctly, and the visible counts were dropped. The cause was a 16 x 16 per-GUI-unit
approximation of a render that the client draws at screen resolution with its own GUI lighting.
These tests use the synthetic texture source (random block textures, no Mojang content); the
opt-in tests at the end build every route item from the user's own jar at test time.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from rsg.core.items import SlotState
from rsg.core.observation import Frame
from rsg.core.stamp import Stamp
from rsg.perception.hud.blocks import BlockModel, euler_rotation, face_role, gui_light, render_block_gui
from rsg.perception.hud.calibration import BlockSample, capture_icon, fit_block_projection
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import BlockProjection, IconKind, IconLibrary, ItemSpec, build_template, default_vocabulary
from rsg.perception.hud.reader import HudReader
from rsg.perception.hud.source import UNRECOGNISED_COUNTS_PREFIX, HudSource
from rsg.perception.hud.sprites import Interval
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, draw_item, draw_stack_overlay, make_library, render_hud
from rsg.perception.overlay.synth import scene
from rsg.perception.text import BitmapFont, LangLexicon

R_GUI = euler_rotation((30.0, 225.0, 0.0))
UP, EAST, NORTH = np.array([0, 1.0, 0]), np.array([1.0, 0, 0]), np.array([0, 0, -1.0])
SLOT_BG = (139, 139, 139)
X, Y = 40, 30


def solid(rgb: tuple[int, int, int]) -> np.ndarray:
    t = np.zeros((16, 16, 4), np.uint8)
    t[..., :3] = rgb
    t[..., 3] = 255
    return t


def slot_frame(scale: int, bg: tuple[int, int, int] = SLOT_BG) -> np.ndarray:
    px = np.zeros((120 * scale, 120 * scale, 3), np.uint8)
    px[...] = bg[::-1]
    return px


# -- the client's GUI geometry and lighting ------------------------------------------------------------------------


def test_gui_lighting_factors_match_the_client() -> None:
    """``setupGui3DDiffuseLighting``: top 0.928, left (east) 0.696, right (north) 0.400 (ambient only)."""
    assert gui_light(R_GUI, UP) == pytest.approx(0.928, abs=0.002)
    assert gui_light(R_GUI, EAST) == pytest.approx(0.696, abs=0.002)
    assert gui_light(R_GUI, NORTH) == pytest.approx(0.400, abs=0.002)
    # times the full-light lightmap entry (0.99): what the live client showed (0.912 / 0.687 / 0.397)
    p = BlockProjection()
    for n, live in ((UP, 0.912), (EAST, 0.687), (NORTH, 0.397)):
        assert p.face_factor(R_GUI, n) == pytest.approx(live, abs=0.01)
    assert (face_role(R_GUI, UP), face_role(R_GUI, EAST), face_role(R_GUI, NORTH)) == ("top", "left", "right")


@pytest.mark.parametrize("scale", [1, 2, 3, 4, 6])
def test_cube_shows_top_east_left_north_right(scale: int) -> None:
    faces = {"up": solid((200, 0, 0)), "east": solid((0, 200, 0)), "north": solid((0, 0, 200)),
             "south": solid((250, 250, 0)), "west": solid((0, 250, 250)), "down": solid((250, 0, 250))}
    img = render_block_gui(BlockModel.cube(faces), BlockProjection(), scale)
    assert isinstance(img, np.ndarray) and img.shape == (16 * scale, 16 * scale, 4)
    n = 16 * scale
    covered = img[..., 3] > 0
    # a 10 * sqrt(2) GUI unit wide hexagon, centred
    cols = np.nonzero(covered.any(axis=0))[0]
    assert abs((cols[-1] - cols[0] + 1) / scale - 10 * np.sqrt(2)) <= 1.0
    def at(fx: float, fy: float) -> np.ndarray:
        return img[int(fy * n), int(fx * n), :3]
    p = BlockProjection()
    assert np.allclose(at(0.5, 0.3), np.floor(np.array([200, 0, 0]) * p.face_factor(R_GUI, UP) + 0.5))
    assert np.allclose(at(0.32, 0.62), np.floor(np.array([0, 200, 0]) * p.face_factor(R_GUI, EAST) + 0.5))
    assert np.allclose(at(0.68, 0.62), np.floor(np.array([0, 0, 200]) * p.face_factor(R_GUI, NORTH) + 0.5))
    # hidden faces never show
    for hidden in ((250, 250, 0), (0, 250, 250), (250, 0, 250)):
        k = np.floor(np.array(hidden) * 0.99 + 0.5)
        assert not (np.abs(img[covered][:, :3] - k).max(axis=-1) < 30).any()


def test_top_face_texture_orientation() -> None:
    """Texel (0, 0) of the top face is the corner x = 0, z = 0, which the GUI rotation puts at the
    top face's right-hand vertex (screen offset (+7.07, +4.33) GUI units from the icon centre)."""
    tex = solid((60, 60, 60))
    tex[0:2, 0:2, :3] = (250, 250, 250)
    s = 8
    img = render_block_gui(BlockModel.cube({"up": tex}), BlockProjection(), s)
    bright = np.argwhere(img[..., 0] > 200)
    assert bright.size
    ex, ey = (8 + 0.625 * 8 * np.sqrt(2)) * s, (8 - 0.625 * 8 * np.cos(np.radians(30))) * s
    assert abs(bright[:, 1].max() - ex) <= 2 and abs(bright[:, 0].mean() - ey) <= 4


def test_explicit_uv_rotation_and_display_are_honoured(assets: SyntheticHudAssets) -> None:
    tex = assets.texture("block/obsidian")
    assert tex is not None
    base = render_block_gui(BlockModel.cube({"up": tex}), BlockProjection(), 3)
    from rsg.perception.hud.blocks import BlockElement, FaceTexture, GuiDisplay

    rot = BlockModel((BlockElement((0, 0, 0), (16, 16, 16), {"up": FaceTexture(tex, None, 180)}),))
    flipped = render_block_gui(rot, BlockProjection(), 3)
    assert not np.array_equal(base, flipped) and np.array_equal(base[..., 3], flipped[..., 3])
    small = BlockModel(BlockModel.cube({"up": tex}).elements, GuiDisplay(scale=(0.4, 0.4, 0.4)))
    assert (render_block_gui(small, BlockProjection(), 3)[..., 3] > 0).sum() < (base[..., 3] > 0).sum()  # type: ignore[index]


def test_legacy_guessed_shading_reads_as_unmeasured() -> None:
    old = BlockProjection.model_validate({"rot_x_deg": 30.0, "rot_y_deg": 225.0, "scale": 0.625, "shade_top": 1.0, "shade_left": 0.8, "shade_right": 0.6, "supersample": 4})
    assert not old.measured and old.shade_top is None
    fitted = BlockProjection(shade_top=0.9, shade_left=0.7, shade_right=0.4)
    assert fitted.measured and fitted.face_factor(R_GUI, UP) == 0.9


# -- recognition at native resolution --------------------------------------------------------------------------------


BLOCKS = ["cobblestone", "oak_planks", "oak_log", "crafting_table", "furnace", "obsidian", "gravel", "netherrack", "iron_ore"]


@pytest.mark.parametrize("scale", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("item", BLOCKS)
def test_block_items_read_with_counts_at_every_scale(item: str, scale: int, ctx: HudGuiContext, library: IconLibrary, font: BitmapFont) -> None:
    t = library.get(f"minecraft:{item}")
    assert t is not None and t.kind is IconKind.BLOCK and t.native
    for count in (1, 7, 32, 64):
        px = slot_frame(scale)
        draw_item(px, t, X, Y, scale)
        draw_stack_overlay(px, font, X, Y, scale, count)
        a = ctx.slots.read(px, X, Y, scale, Interval.solid(16, 16, SLOT_BG))
        assert a.reading.state is SlotState.STACK, (item, scale, count, a.detail, a.match)
        assert a.reading.stack is not None and a.reading.stack.item == t.item and a.reading.stack.count == count
        assert a.reading.confidence >= 0.9 and not a.match.approximate


def test_live_regression_hotbar_blocks_over_the_world(ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary) -> None:
    """The live failing hotbar (cobblestone x32, oak planks x7, bread x3, iron pickaxe) at GUI scale 3,
    over a bright and a dark scene behind the translucent hotbar."""
    sc = HudScene(hotbar=[("cobblestone", 32), ("oak_planks", 7), ("bread", 3), ("iron_pickaxe", 1)] + [None] * 5, selected=1, health=15, hunger=18)
    for kind in ("gradient", "dark"):
        px = scene(2880, 1744, seed=3, kind=kind)
        render_hud(px, assets, library, sc, 3)
        p = HudReader(ctx).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=3))
        got = [(a.reading.stack.item, a.reading.stack.count) if a.reading.stack else a.reading.state.value for a in p.hotbar[:5]]
        assert got == [("minecraft:cobblestone", 32), ("minecraft:oak_planks", 7), ("minecraft:bread", 3), ("minecraft:iron_pickaxe", 1), "empty"], kind
        assert p.hotbar_counts()[:5] == (32, 7, 3, None, None)


def test_similar_block_textures_are_not_confused(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon) -> None:
    """Two blocks whose textures differ by a uniform +24 shift (stone vs cobblestone grade): each reads as itself."""
    lib = IconLibrary()
    base = assets.texture("block/stone")
    assert base is not None
    near = base.copy()
    near[..., :3] = np.clip(near[..., :3].astype(int) + 24, 0, 255).astype(np.uint8)
    for name, tex in (("minecraft:stone", base), ("minecraft:andesite", near)):
        model = BlockModel.cube({k: tex for k in ("up", "north", "east")})
        from rsg.perception.hud.blocks import area_average
        from rsg.perception.hud.icons import ItemTemplate

        lib.add(ItemTemplate(name, None, area_average(render_block_gui(model, BlockProjection(), 4), 4), IconKind.BLOCK, block=model, projection=BlockProjection()))  # type: ignore[arg-type]
    c = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    for name in ("minecraft:stone", "minecraft:andesite"):
        t = lib.get(name)
        assert t is not None
        px = slot_frame(3)
        draw_item(px, t, X, Y, 3)
        a = c.slots.read(px, X, Y, 3, Interval.solid(16, 16, SLOT_BG))
        assert a.reading.stack is not None and a.reading.stack.item == name, (name, a.match)


def test_unrecognised_block_still_reports_its_count(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary) -> None:
    """An icon outside the vocabulary reads UNKNOWN (never guessed) but its verified count is kept."""
    vocab = [s for s in default_vocabulary() if s.item != "minecraft:cobblestone"]
    lib = make_library(assets, vocab)
    assert lib.get("minecraft:cobblestone") is None
    c = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    sc = HudScene(hotbar=[("cobblestone", 32), ("oak_planks", 7)] + [None] * 7, selected=0, health=20, hunger=20)
    px = scene(1280, 720, seed=5, kind="gradient")
    render_hud(px, assets, library, sc, 3)
    src = HudSource(c)
    r = src.read_frame(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=3), Stamp(tick=1))
    slot0 = r.value.hotbar[0]
    assert slot0.state is SlotState.UNKNOWN and slot0.stack is None
    p = src.last_parse
    assert p is not None and p.hotbar[0].count_value == 32 and p.hotbar[0].unknown_with_count
    assert p.hotbar_counts()[:2] == (32, 7)
    assert r.value.hotbar[1].stack is not None and r.value.hotbar[1].stack.count == 7
    assert r.detail is not None and UNRECOGNISED_COUNTS_PREFIX + "slot 0 x32" in r.detail
    assert "count 32 read" in p.hotbar[0].detail


def test_area_fallback_without_native_pixels_is_capped(ctx: HudGuiContext, library: IconLibrary) -> None:
    """Callers with only 16 x 16 samples still get block reads, flagged approximate (confidence <= 0.85)."""
    from rsg.perception.hud.sprites import sample_area, sample_centres

    t = library.get("minecraft:obsidian")
    assert t is not None
    px = slot_frame(4)
    draw_item(px, t, X, Y, 4)
    m = ctx.matcher.match(sample_centres(px, X, Y, 16, 16, 4), sample_area(px, X, Y, 16, 16, 4), Interval.solid(16, 16, SLOT_BG))
    assert m.state == "item" and m.item == "minecraft:obsidian" and m.approximate and m.confidence <= 0.85


# -- per-machine calibration -----------------------------------------------------------------------------------------


def test_fit_block_projection_recovers_machine_shading(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon) -> None:
    """A client whose block faces are shaded differently (another driver / pack): reads fail until the
    face factors are fitted from known slots, then succeed."""
    machine = BlockProjection(shade_top=0.80, shade_left=0.55, shade_right=0.30)
    truth = make_library(assets)
    truth.reproject(machine)
    lib = make_library(assets)
    c = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    bg = Interval.solid(16, 16, SLOT_BG)
    frames = []
    for item in ("cobblestone", "oak_planks", "furnace"):
        px = slot_frame(3)
        draw_item(px, truth.get(f"minecraft:{item}"), X, Y, 3)  # type: ignore[arg-type]
        draw_stack_overlay(px, font, X, Y, 3, 12)
        frames.append((item, px))
    assert all(c.slots.read(px, X, Y, 3, bg).reading.state is SlotState.UNKNOWN for _, px in frames)
    proj, fit = fit_block_projection(lib, [BlockSample(px, X, Y, 3, f"minecraft:{i}") for i, px in frames], counts=c.counts)
    assert proj.shade_top == pytest.approx(0.80, abs=0.01)
    assert proj.shade_left == pytest.approx(0.55, abs=0.01)
    assert proj.shade_right == pytest.approx(0.30, abs=0.01)
    assert fit.residual < 1.0 and min(fit.pixels.values()) > 100
    # the library was re-rendered: the same frames now read, and a block not used in the fit too
    for item, px in frames:
        a = c.slots.read(px, X, Y, 3, bg)
        assert a.reading.stack is not None and a.reading.stack.item == f"minecraft:{item}" and a.reading.stack.count == 12
    px = slot_frame(3)
    draw_item(px, truth.get("minecraft:obsidian"), X, Y, 3)  # type: ignore[arg-type]
    assert c.slots.read(px, X, Y, 3, bg).reading.stack.item == "minecraft:obsidian"  # type: ignore[union-attr]


def test_native_capture_of_a_special_item_round_trips(tmp_path: Path, font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon) -> None:
    """Beds and shields have no derivable template: a practice-mod capture at the machine's scale is kept
    per screen pixel, persisted, and recognised at that scale."""
    rng = np.random.default_rng(7)
    bed = np.zeros((48, 48, 4), np.float32)  # a "3-D" special icon with sub-GUI-unit detail
    bed[10:40, 6:44, :3] = rng.integers(30, 230, size=(30, 38, 3))
    bed[10:40, 6:44, 3] = 255
    lib = IconLibrary.from_textures(assets, [ItemSpec(item="minecraft:obsidian")])
    c = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    bg = Interval.solid(16, 16, SLOT_BG)
    from rsg.perception.hud.synth import blit_native

    px = slot_frame(3)
    blit_native(px, bed, X, Y, 3)
    assert c.slots.read(px, X, Y, 3, bg).reading.state is SlotState.UNKNOWN
    t = capture_icon(lib, px, X, Y, 3, "minecraft:white_bed", bg, counts=c.counts)
    assert t is not None and t.native_at(3) and not t.native_at(2)
    path = lib.save_captured(tmp_path / "icons.npz")
    fresh = IconLibrary.from_textures(assets, [ItemSpec(item="minecraft:obsidian")])
    assert fresh.load_captured(path) == 1
    got = fresh.get("minecraft:white_bed")
    assert got is not None and got.native_scale == 3 and got.native_rgba is not None and np.array_equal(got.native_rgba, t.native_rgba)
    c2 = HudGuiContext(font, assets, lexicon=lexicon, library=fresh)
    px2 = slot_frame(3, (100, 100, 100))
    blit_native(px2, bed, X + 20, Y, 3)
    draw_stack_overlay(px2, font, X + 20, Y, 3, 2)
    a = c2.slots.read(px2, X + 20, Y, 3, Interval.solid(16, 16, (100, 100, 100)))
    assert a.reading.stack is not None and a.reading.stack.item == "minecraft:white_bed" and a.reading.stack.count == 2


# -- the user's own jar (skipped unless configured) ------------------------------------------------------------------

ROUTE_BLOCKS = ["oak_log", "spruce_log", "birch_log", "oak_planks", "spruce_planks", "birch_planks", "cobblestone",
                "crafting_table", "furnace", "iron_ore", "gold_ore", "gravel", "obsidian", "netherrack", "crimson_stem", "warped_planks",
                "stone", "granite", "diorite", "andesite", "sandstone"]  # stone variants: incidental pickups (FULL_to_nether F1)
ROUTE_FLAT = ["stick", "iron_ingot", "gold_ingot", "coal", "charcoal", "flint", "bucket", "water_bucket", "lava_bucket",
              "flint_and_steel", "ender_pearl", "blaze_rod", "blaze_powder", "ender_eye", "bow", "arrow", "bread",
              "cooked_beef", "cooked_porkchop", "baked_potato", "golden_carrot", "rotten_flesh", "golden_boots", "string",
              "torch", "gold_nugget", "iron_nugget", "iron_pickaxe", "stone_pickaxe", "wooden_pickaxe", "iron_axe",
              "wheat_seeds", "oak_sapling", "birch_sapling", "spruce_sapling", "clay_ball", "lapis_lazuli"]
ROUTE_SPECIAL = ["shield", "white_bed", "red_bed"]


def _jar() -> str:
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
    return jar


@pytest.mark.untested_integration
def test_real_jar_route_items_resolve() -> None:
    from rsg.perception.hud.textures import JarTextureSource

    tex = JarTextureSource(_jar())
    for name in ROUTE_BLOCKS:
        t = build_template(tex, ItemSpec(item=f"minecraft:{name}"))
        assert t is not None and t.kind is IconKind.BLOCK and t.block is not None and not t.block.unsupported, name
        assert t.block.display is not None and t.block.display.rotation == (30.0, 225.0, 0.0), name
    for name in ROUTE_FLAT:
        t = build_template(tex, ItemSpec(item=f"minecraft:{name}"))
        assert t is not None and t.kind is IconKind.FLAT, name
    for name in ROUTE_SPECIAL:  # entity-rendered: per-machine capture only
        assert build_template(tex, ItemSpec(item=f"minecraft:{name}")) is None, name
    vocab = {s.item for s in default_vocabulary()}
    assert {f"minecraft:{n}" for n in ROUTE_BLOCKS + ROUTE_FLAT + ["shield", "white_bed"]} <= vocab


@pytest.mark.untested_integration
@pytest.mark.parametrize("scale", [2, 3, 4])
def test_real_jar_route_hotbars_read(scale: int) -> None:
    """Every route item, rendered from the jar as the client draws it, over the real hotbar sprite."""
    from rsg.perception.hud.textures import JarTextureSource

    tex = JarTextureSource(_jar())
    lib = IconLibrary.from_textures(tex)
    ctx = HudGuiContext(BitmapFont.from_assets(tex.assets), tex, lexicon=LangLexicon.from_assets(tex.assets), library=lib)
    items = ROUTE_BLOCKS + ROUTE_FLAT
    wrong = []
    for k in range(0, len(items), 9):
        chunk = items[k : k + 9]
        counts = [1 if n.endswith(("_pickaxe", "_axe", "bow", "_boots", "flint_and_steel", "bucket")) else (k + i) % 63 + 2 for i, n in enumerate(chunk)]
        sc = HudScene(hotbar=[(n, c) for n, c in zip(chunk, counts)] + [None] * (9 - len(chunk)), selected=0, health=20, hunger=20)
        for kind in ("gradient", "dark"):
            px = scene(1708, 960, seed=k, kind=kind)
            render_hud(px, tex, lib, sc, scale, font=ctx.font)
            p = HudReader(ctx).read(Frame(frame_id=1, pixels=px, wall=0.0, gui_scale=scale))
            for i, (n, c) in enumerate(zip(chunk, counts)):
                st = p.hotbar[i].reading
                if st.stack is None or st.stack.item != f"minecraft:{n}" or st.stack.count != c:
                    wrong.append((scale, kind, n, c, st.state.value, st.stack))
    assert not wrong, wrong


# -- counts next to light icon pixels; the jar font's nested digit shapes -----------------------------------------


def test_light_icon_pixels_left_of_a_count_do_not_hide_it(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon) -> None:
    """Arrow fletching / string over the dark hotbar: white icon pixels with a shadow-grey neighbour left of
    the digits looked like a damaged leading digit, so the count (and the slot) read UNKNOWN. The count
    stands when the recognised icon itself predicts those pixels."""
    from rsg.perception.hud.icons import ItemTemplate

    dark = (60, 60, 60)  # close to the font shadow grey (63)
    rgba = np.zeros((16, 16, 4), np.float32)
    rng = np.random.default_rng(3)
    rgba[2:14, 2:14, :3] = rng.integers(90, 180, size=(12, 12, 3))
    rgba[2:14, 2:14, 3] = 255
    rgba[9:13, 5:8, :3] = 250  # white streak where a tens digit would sit ...
    rgba[10:14, 8, :3] = 60  # ... with dark (shadow-grey) pixels down-right of it
    lib = IconLibrary([ItemTemplate("minecraft:arrow", None, rgba, IconKind.FLAT)])
    c = HudGuiContext(font, assets, lexicon=lexicon, library=lib)
    for count in (3, 7, 9):
        px = slot_frame(2, dark)
        draw_item(px, rgba, X, Y, 2)
        draw_stack_overlay(px, font, X, Y, 2, count)
        a = c.slots.read(px, X, Y, 2, Interval.solid(16, 16, dark))
        assert a.reading.stack is not None and (a.reading.stack.item, a.reading.stack.count) == ("minecraft:arrow", count), (count, a.detail)
    # the same white ink on an icon that does not predict it stays a suspected damaged digit
    other = rgba.copy()
    other[9:13, 5:8, :3] = 120  # (the frame still shows white there)
    lib2 = IconLibrary([ItemTemplate("minecraft:arrow", None, other, IconKind.FLAT)])
    c2 = HudGuiContext(font, assets, lexicon=lexicon, library=lib2)
    px = slot_frame(2, dark)
    draw_item(px, rgba, X, Y, 2)
    draw_stack_overlay(px, font, X, Y, 2, 7)
    assert c2.slots.read(px, X, Y, 2, Interval.solid(16, 16, dark)).reading.state is SlotState.UNKNOWN


@pytest.mark.untested_integration
@pytest.mark.parametrize("scale", [1, 2, 3, 4])
def test_real_jar_font_counts_round_trip(scale: int) -> None:
    """The jar font's "3" is a stroke subset of its "8" (and "13" of "18"): every count 2..64 reads."""
    from rsg.perception.hud.counts import CountReader
    from rsg.perception.hud.textures import JarTextureSource

    tex = JarTextureSource(_jar())
    font = BitmapFont.from_assets(tex.assets)
    reader = CountReader(font)
    bad = []
    for count in range(2, 65):
        px = slot_frame(scale)
        draw_stack_overlay(px, font, X, Y, scale, count)
        r = reader.read(px, X, Y, scale)
        if r.count != count:
            bad.append((count, r.count, r.suspicious))
    assert not bad, bad
