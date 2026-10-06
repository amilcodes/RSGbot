"""Regressions found on a live 1.16.1 client (Retina Mac, GUI scale "Auto"), reproduced on synthetic frames.

Each test draws what the real client showed with the synthetic assets (no Mojang assets):

* the client's ceil-rounded scaled height puts the hotbar's bottom GUI row partly below the
  window (2992 x 1800 at scale 7: 1 of 7 pixel rows visible); its centre sample fell outside
  the frame and the NaN row failed hotbar verification, so every HUD read was UNKNOWN;
* the configured GUI scale (profile default 2, stamped on frames by the shell) disagreed with
  the client's "Auto" scale (7, later 5 after an options change) and nothing was recognised;
* a mid-session GUI-scale change left a stale verified scale behind;
* the Esc game menu dims the whole HUD (``fillGradient`` 0xC0101010 -> 0xD0101010), so the
  dimmed hotbar never verified and the HUD under a pause read UNKNOWN;
* a whole-window capture includes the macOS title bar (56 px on Retina), which is not a
  multiple of most GUI scales and put top-anchored elements (effects) on the window chrome.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
import pytest

from rsg.core.items import SlotState
from rsg.core.observation import Frame, ScreenType
from rsg.core.stamp import Stamp
from rsg.perception.gui import synth as gs
from rsg.perception.gui.screen import ScreenReader
from rsg.perception.gui.source import ScreenSource
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import IconLibrary
from rsg.perception.hud.reader import HudReader, undim_rows
from rsg.perception.hud.source import HudSource
from rsg.perception.hud.sprites import sample_centres
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, render_hud
from rsg.perception.overlay.synth import scene
from rsg.perception.text import BitmapFont, LangLexicon

SCENE = HudScene(
    hotbar=[("ender_pearl", 12), None, ("cobblestone", 64), ("bread", 5), None, None, ("bucket", 1), None, ("obsidian", 10)],
    selected=3,
    health=17,
    hunger=14,
    armor=6,
    xp_level=7,
    xp_progress=0.4,
    effects=[("fire_resistance", 1.0)],
)


@pytest.fixture
def fresh_ctx(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary) -> HudGuiContext:
    """A context of its own: verified GUI scales are remembered per context."""
    return HudGuiContext(font, assets, lexicon=lexicon, library=library)


def frame_of(px: np.ndarray, *, gui_scale: int | None = None, fid: int = 1) -> Frame:
    return Frame(frame_id=fid, pixels=px, wall=0.0, gui_scale=gui_scale)


def hud_frame(assets: SyntheticHudAssets, library: IconLibrary, scale: int, size: tuple[int, int], sc: HudScene = SCENE, *, kind: str = "gradient", seed: int = 0) -> np.ndarray:
    px = scene(size[0], size[1], seed=seed, kind=kind)
    render_hud(px, assets, library, sc, scale)
    return px


def check_scene(st, sc: HudScene = SCENE, *, effects: bool = True) -> None:
    assert st.health == float(sc.health)
    assert st.hunger == sc.hunger
    assert st.armor == sc.armor
    assert st.selected_slot == sc.selected
    assert st.xp_level == sc.xp_level
    got = [(s.stack.item, s.stack.count) if s.stack is not None else None for s in st.hotbar]
    assert got == [(f"minecraft:{x[0]}", x[1]) if x else None for x in sc.hotbar]
    if effects:
        assert st.effects is not None and [e.effect for e in st.effects] == [f"minecraft:{n}" for n, _ in sc.effects]


def title_bar(width: int, rows: int = 56) -> np.ndarray:
    """A light-appearance macOS title bar: grey 246, title text in the middle, buttons at the left,
    a separator at the bottom (what CGWindowListCreateImage of the window returns)."""
    bar = np.full((rows, width, 3), 246, np.uint8)
    bar[rows - 2] = 208
    bar[rows - 1] = 233
    mid = width // 2
    bar[20:34, mid - 120 : mid + 120 : 3] = 40  # title glyph strokes
    for k in range(3):
        cx = 26 + 40 * k
        bar[18:38, cx - 10 : cx + 10] = (90, 90, 230) if k == 0 else (60, 190, 250) if k == 1 else (80, 200, 90)
    return bar


# -- sampling -------------------------------------------------------------------------------------------------------


def test_sample_centres_reads_a_partly_visible_edge_block() -> None:
    """A GUI unit cut by the frame edge is sampled at its visible pixel nearest the centre; a unit
    wholly outside stays NaN."""
    px = np.zeros((22, 30, 3), np.uint8)
    px[21] = (10, 20, 30)  # the only visible pixel row of GUI row 3 at scale 7 (rows 21..27)
    px[:, 28:] = (1, 2, 3)  # 2 visible columns of GUI column 4 (28..34)
    out = sample_centres(px, 0, 0, 5, 4, 7)
    assert np.allclose(out[3, 0], (30, 20, 10))  # RGB
    assert np.allclose(out[0, 4], (3, 2, 1))
    out2 = sample_centres(px, 0, 0, 5, 5, 7)
    assert np.isnan(out2[4]).all()  # GUI row 4 starts at 28 > 21: wholly outside


@pytest.mark.parametrize("size,scale", [((1280, 721), 3), ((1600, 1201), 5), ((2992, 1800), 7)])
def test_hotbar_with_clipped_bottom_row(size: tuple[int, int], scale: int, fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary) -> None:
    """Live bug: at 2992 x 1800 and scale 7 the hotbar's last GUI row shows 1 pixel row; the HUD read UNKNOWN."""
    w, h = size
    assert 0 < h % scale <= scale // 2  # the bottom GUI row's centre lies below the frame
    px = hud_frame(assets, library, scale, size)
    p = HudReader(fresh_ctx).read(frame_of(px, gui_scale=scale))
    assert p.visible, p.detail
    check_scene(p.to_state())


# -- GUI scale ------------------------------------------------------------------------------------------------------


def test_profile_scale_disagreeing_with_client_is_corrected_from_the_hotbar(fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary) -> None:
    """Live bug: the profile said 2 (frames stamped gui_scale=2), the client used "Auto" (4 here)."""
    px = hud_frame(assets, library, 4, (1920, 1080))
    src = HudSource(fresh_ctx)
    r = src.read_frame(frame_of(px, gui_scale=2), Stamp(wall=0.0))
    assert r.value is not None, r.detail
    check_scene(r.value)
    assert src.last_parse is not None and src.last_parse.geometry is not None and src.last_parse.geometry.scale == 4
    assert "gui_scale" in src.last_parse.notes and "GUI scale 4" in (r.detail or "")
    # the screen reader uses the verified scale for the same image size
    st = ScreenSource(fresh_ctx).read_frame(frame_of(px, gui_scale=2), Stamp(wall=0.0)).value
    assert st.screen is ScreenType.IN_GAME


def test_menu_scale_detected_from_its_title(fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str]) -> None:
    """Live bug: the Game Menu at "Auto" scale (7 live; 4 here) under a profile scale of 2 read UNKNOWN."""
    px = hud_frame(assets, library, 4, (1920, 1080))
    gs.render_pause_menu(px, assets, font, lang, 4)
    p = ScreenReader(fresh_ctx).read(frame_of(px, gui_scale=2))
    assert p.screen is ScreenType.PAUSE_MENU, p.classification.evidence
    assert p.geometry.scale == 4
    r = p.widgets["pause_menu.back_to_game"]
    sw = -(-1920 // 4)
    assert (r.x, r.y, r.w, r.h) == ((sw // 2 - 102) * 4, (-(-1080 // 4) // 4 + 8) * 4, 204 * 4, 20 * 4)


def test_gui_scale_change_mid_session(fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary) -> None:
    """Live: the user switched GUI scale 7 -> 5 in the options; a verified scale must not stick."""
    reader = HudReader(fresh_ctx)
    for fid, s in enumerate([4, 3, 4, 2], start=1):
        px = hud_frame(assets, library, s, (1920, 1080), seed=fid)
        p = reader.read(frame_of(px, gui_scale=2, fid=fid))
        assert p.visible and p.geometry is not None and p.geometry.scale == s, (s, p.detail)
        check_scene(p.to_state())


def test_scale_probe_is_throttled_while_nothing_verifies(fresh_ctx: HudGuiContext) -> None:
    """A screen without a hotbar (title screen, loading) must not probe every scale every frame."""
    calls = [fresh_ctx.scale_probe_due("hud", 1920, 1080) for _ in range(25)]
    assert calls[0] and calls[fresh_ctx.SCALE_PROBE_INTERVAL] and sum(calls) == 3
    fresh_ctx.reset_scale_probe("hud", 1920, 1080)
    assert fresh_ctx.scale_probe_due("hud", 1920, 1080)


# -- menu dim -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
def test_hud_read_through_the_pause_menu_dim(scale: int, fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str]) -> None:
    """Live bug: under the Esc game menu the dimmed hotbar never verified (HUD UNKNOWN while paused)."""
    px = hud_frame(assets, library, scale, (1280, 720), seed=scale)
    gs.render_pause_menu(px, assets, font, lang, scale)
    src = HudSource(fresh_ctx)
    r = src.read_frame(frame_of(px, gui_scale=scale), Stamp(wall=0.0))
    assert r.value is not None, r.detail
    st = r.value
    check_scene(st, effects=False)
    assert st.effects is None and st.attack_cooldown is None  # not un-dimmed: unknown, never "none"
    assert "menu_dim" in (r.detail or "")
    assert ScreenReader(fresh_ctx).read(frame_of(px, gui_scale=scale)).screen is ScreenType.PAUSE_MENU


def test_undim_rows_inverts_the_gradient(fresh_ctx: HudGuiContext) -> None:
    rng = np.random.default_rng(0)
    px = rng.integers(0, 256, size=(300, 40, 3), dtype=np.uint8)
    dimmed = px.copy()
    gs.gradient(dimmed, 1, 0xC0101010, 0xD0101010)
    out = undim_rows(dimmed, 200, fresh_ctx.overlay.layout.pause_dim)
    assert np.array_equal(out[:200], dimmed[:200])  # rows above y0 untouched
    err = np.abs(out[200:].astype(int) - px[200:].astype(int))
    assert err.max() <= 6 and err.mean() < 2.5  # 8-bit rounding of the dim, amplified ~5x


def test_dimmed_frame_without_a_hotbar_stays_unknown(fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, font: BitmapFont, lang: dict[str, str]) -> None:
    px = scene(1280, 720, seed=5, kind="noise")
    gs.render_pause_menu(px, assets, font, lang, 2)  # HUD hidden (F1) behind the menu
    p = HudReader(fresh_ctx).read(frame_of(px, gui_scale=2))
    assert not p.visible


# -- window chrome ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 3])
def test_whole_window_capture_with_title_bar(scale: int, fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary) -> None:
    """Live: frames from a window capture start with a 56 px title bar; HUD rows and the effect boxes
    at the top right must be read from the game image below it (56 is not a multiple of 3)."""
    game = hud_frame(assets, library, scale, (1280, 720), seed=7)
    px = np.concatenate([title_bar(1280), game], axis=0)
    src = HudSource(fresh_ctx)
    r = src.read_frame(frame_of(px), Stamp(wall=0.0))
    assert r.value is not None, r.detail
    check_scene(r.value)
    g = src.last_parse.geometry
    assert g is not None and g.origin_px == (0, 56) and g.scale == scale
    rect = g.rect(0, 0, 1, 1)
    assert (rect.x, rect.y) == (0, 56)  # clicks map back into the captured frame


# -- one geometry decision shared by the overlay and HUD readers (second live bring-up) ---------------------------


def _f3_hud_frame(assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, scale: int, *, f3: bool, seed: int) -> np.ndarray:
    from rsg.core.units import Vec3
    from rsg.perception.overlay.synth import F3Scene, render_f3

    px = hud_frame(assets, library, scale, (1920, 1080), seed=seed)
    if f3:
        sc = F3Scene(Vec3(10.5, 64.0, -3.25))
        render_f3(px, font, scale, sc.left_lines(), sc.right_lines())
    return px


def test_overlay_and_hud_share_one_geometry_decision(font: BitmapFont, assets: SyntheticHudAssets, lexicon: LangLexicon, library: IconLibrary) -> None:
    """Live: the overlay context kept scale 7 (from F3) while the HUD had verified 5 from the hotbar,
    so chat / subtitles / boss bar read at a scale the HUD knew was wrong. One GeometryState now
    serves both, and the hotbar re-validates (and corrects) it on frames where F3 is closed."""
    from rsg.perception.overlay import F3Source, GeometryState, OverlayContext

    st = GeometryState()
    overlay = OverlayContext(font, lexicon=lexicon, geometry=st)
    hud_ctx = HudGuiContext(font, assets, lexicon=lexicon, library=library, geometry=st)
    hud = HudSource(hud_ctx)
    f3 = F3Source(overlay)
    seq = [(4, True), (3, False), (3, False), (4, False), (2, True)]
    for fid, (s, with_f3) in enumerate(seq, start=1):
        frame = frame_of(_f3_hud_frame(assets, library, font, s, f3=with_f3, seed=fid), gui_scale=2, fid=fid)
        rd = f3.read_frame(frame, Stamp(wall=0.0))  # the overlay source asks first, as in the body
        assert overlay.geometry_for(frame).scale == s, (fid, s)
        r = hud.read_frame(frame, Stamp(wall=0.0))
        assert r.value is not None, r.detail
        check_scene(r.value)
        assert hud.last_parse is not None and hud.last_parse.geometry.scale == s
        assert (rd.value is not None) is with_f3


def test_hotbar_revalidates_through_the_menu_dim(fresh_ctx: HudGuiContext, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str]) -> None:
    """Scale 3 verified in game, then the Esc menu at scale 4 with F3 closed: the dimmed hotbar decides."""
    assert fresh_ctx.overlay.geometry_for(frame_of(hud_frame(assets, library, 3, (1920, 1080)), gui_scale=2, fid=1)).scale == 3
    px = hud_frame(assets, library, 4, (1920, 1080), seed=4)
    gs.render_pause_menu(px, assets, font, lang, 4)
    g = fresh_ctx.geometry(frame_of(px, gui_scale=2, fid=2))
    assert g.scale == 4


def test_factories_share_the_geometry_per_settings_object() -> None:
    from rsg.core.config import Settings
    from rsg.perception.overlay import shared_geometry_state

    a, b = Settings(), Settings()
    assert shared_geometry_state(a, None) is shared_geometry_state(a, None)
    assert shared_geometry_state(a, None) is not shared_geometry_state(b, None)
    assert shared_geometry_state(a, "m1") is not shared_geometry_state(a, None)
