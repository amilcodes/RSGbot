"""Source factory (jar, NotConfigured), HUD/GUI calibration store, layout overrides, real-jar opt-in check."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

import numpy as np
import pytest

from rsg.core.availability import Availability
from rsg.core.config import PathsConfig, Settings
from rsg.core.errors import NotConfigured
from rsg.core.observation import Frame, ObsChannel, ReadingStatus, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.registry import load_factory
from rsg.core.stamp import Stamp
from rsg.perception.gui import synth as gs
from rsg.perception.hud.calibration import HudGuiCalibration, HudGuiCalibrationStore
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.factory import availability, hud_gui_context_from_settings
from rsg.perception.hud.icons import IconKind, IconLibrary
from rsg.perception.hud.layout import HotbarLayout, HudLayout
from rsg.perception.hud.reader import HudReader
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, render_hud, write_synthetic_jar
from rsg.perception.text import BitmapFont, LangLexicon

ENTRY = "rsg.perception.hud:hud_gui_sources_from_settings"


def test_entry_point_fails_closed_without_a_jar(tmp_path: Path) -> None:
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path))
    fn = load_factory(ENTRY)
    with pytest.raises(NotConfigured) as e:
        fn(settings)
    assert e.value.config_key == "paths.client_jar_path"
    rep = availability(settings)
    assert rep.availability is Availability.NOT_CONFIGURED and rep.component == "perception.hud_gui"
    broken = tmp_path / "not_a_jar.jar"
    broken.write_bytes(b"nope")
    assert availability(Settings(paths=PathsConfig(client_jar_path=broken))).availability is Availability.UNAVAILABLE


def _jar_settings(tmp_path: Path, assets: SyntheticHudAssets) -> Settings:
    jar = write_synthetic_jar(tmp_path / "1.16.1.jar", assets)
    return Settings(paths=PathsConfig(client_jar_path=jar, calibration_dir=tmp_path / "cal"))


async def test_sources_from_a_jar_read_frames(tmp_path: Path, assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont, lang: dict[str, str], make_frame: Callable[..., Frame]) -> None:
    settings = _jar_settings(tmp_path, assets)
    assert availability(settings).availability is Availability.UNTESTED
    sources = load_factory(ENTRY)(settings, machine_id="m-test")
    assert [s.channel for s in sources] == [ObsChannel.HUD, ObsChannel.SCREEN]
    assert [s.provenance for s in sources] == [Provenance.PIXEL_HUD, Provenance.PIXEL_GUI]
    assert sources[0].ctx is sources[1].ctx
    sc = HudScene(hotbar=[("ender_pearl", 12), ("cobblestone", 30), None, ("bread", 4)] + [None] * 5, health=14, hunger=11)
    r = await sources[0].read(make_frame(lambda px, s: render_hud(px, assets, library, sc, s), 2), Stamp(tick=1))
    # a fresh machine has no validated HUD / GUI record: values are read, status capped
    assert r.status is ReadingStatus.LOW_CONFIDENCE and r.detail is not None and "uncalibrated layout" in r.detail
    assert r.value.health == 14.0 and r.value.hotbar[1].stack.count == 30
    r = await sources[1].read(make_frame(lambda px, s: gs.render_pause_menu(px, assets, font, lang, s), 2), Stamp(tick=2))
    assert r.value.screen is ScreenType.PAUSE_MENU and "pause_menu.save_and_quit" in r.value.widgets


def test_calibration_store_round_trip_and_captured_icons(tmp_path: Path, assets: SyntheticHudAssets, library: IconLibrary, make_frame: Callable[..., Frame]) -> None:
    settings = _jar_settings(tmp_path, assets)
    store = HudGuiCalibrationStore.from_settings(settings, "m-test")
    prof = settings.client
    rec = store.load(prof)
    assert rec.is_default and rec.calibration_key == prof.calibration_key()
    # captured template for the shield (special item: not derivable from textures)
    shield = library.get("minecraft:shield")
    assert shield is not None and shield.kind is IconKind.CAPTURED
    lib = IconLibrary()
    lib.add(shield)
    store.save_icons(prof, lib)
    path = store.save(rec.model_copy(update={"notes": "measured with the practice mod", "validated_refs": ("practice:hud-1",)}))
    assert path.parent.name == "hud_gui"
    again = store.load(prof)
    assert not again.is_default and again.notes.startswith("measured") and again.updated_at is not None
    # the factory picks the captured shield up from the store
    ctx = hud_gui_context_from_settings(settings, machine_id="m-test")
    assert ctx.library.get("minecraft:shield") is not None
    st = HudReader(ctx).read(make_frame(lambda px, s: render_hud(px, assets, library, HudScene(offhand=("shield", 1)), s), 2)).to_state()
    assert st.offhand is not None and st.offhand.stack is not None and st.offhand.stack.item == "minecraft:shield"
    # records of another machine are refused
    other = HudGuiCalibrationStore(settings.paths.calibration_dir, "m-other")
    with pytest.raises(ValueError):
        other.save(again)
    # the overlay store's key listing is unaffected by the hud_gui subdirectory
    from rsg.perception.calibration import CalibrationStore

    assert CalibrationStore(settings.paths.calibration_dir, "m-test").keys() == []


def test_layout_override_is_honoured(font: BitmapFont, assets: SyntheticHudAssets, library: IconLibrary, lexicon: LangLexicon, make_frame: Callable[..., Frame]) -> None:
    moved = HudLayout(hotbar=HotbarLayout(half_width=111))  # this machine's hotbar sits 20 units further left
    sc = HudScene(hotbar=[("bread", 9)] + [None] * 8, selected=4)
    frame = make_frame(lambda px, s: render_hud(px, assets, library, sc, s, layout=moved), 2)
    default_ctx = HudGuiContext(font, assets, lexicon=lexicon, library=library)
    assert not HudReader(default_ctx).read(frame).visible  # the hotbar is not where the defaults expect it
    cal = HudGuiCalibration(hud=moved)
    ctx = HudGuiContext(font, assets, lexicon=lexicon, library=library, hud_gui=cal)
    st = HudReader(ctx).read(frame).to_state()
    assert st.selected_slot == 4 and st.hotbar[0].stack is not None and st.hotbar[0].stack.count == 9
    assert HudGuiCalibration.model_validate_json(cal.model_dump_json()).hud.hotbar.half_width == 111


def test_known_widgets_cover_the_state_and_sim_bodies() -> None:
    from rsg.perception.gui.widgets import known_widgets

    known = known_widgets()
    for w in ("death.respawn", "death.title_screen", "pause_menu.back_to_game", "pause_menu.options", "pause_menu.save_and_quit", "inventory.recipe_book_toggle", "options.done"):
        assert w in known


# -- the user's real jar (skipped unless configured) -----------------------------------------------------------


@pytest.mark.untested_integration
def test_real_jar_sheets_and_hud_round_trip() -> None:
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
    from rsg.core.observation import Frame as F
    from rsg.perception.hud.textures import JarTextureSource
    from rsg.perception.overlay.synth import scene

    tex = JarTextureSource(jar)
    lay = HudLayout()
    for sheet in ("icons", "widgets", "container/inventory", "recipe_book"):
        img = tex.texture(f"gui/{sheet}")
        assert img is not None and img.shape[0] >= 256 and img.shape[1] >= 256, sheet
    lib = IconLibrary.from_textures(tex)
    for item in ("minecraft:ender_pearl", "minecraft:blaze_rod", "minecraft:bucket", "minecraft:iron_pickaxe", "minecraft:bread"):
        t = lib.get(item)
        assert t is not None and t.kind is IconKind.FLAT, item
    assert lib.get("minecraft:obsidian") is not None and lib.get("minecraft:obsidian").kind is IconKind.BLOCK  # type: ignore[union-attr]
    ctx = HudGuiContext(BitmapFont.from_assets(tex.assets), tex, lexicon=LangLexicon.from_assets(tex.assets), library=lib)
    sc = HudScene(hotbar=[("ender_pearl", 12), ("bucket", 1), None, ("bread", 5)] + [None] * 5, selected=1, health=13, hunger=15, armor=0)
    for scale in (2, 3):
        px = scene(1280, 720, seed=scale, kind="dark")
        render_hud(px, tex, lib, sc, scale, layout=lay, font=ctx.font)
        st = HudReader(ctx).read(F(frame_id=1, pixels=px, wall=0.0, gui_scale=scale)).to_state()
        assert st.health == 13.0 and st.hunger == 15 and st.selected_slot == 1
        assert [s.stack.count if s.stack else None for s in st.hotbar[:4]] == [12, 1, None, 5]
    assert np.isfinite(scale)


def test_capture_icon_from_a_known_slot(assets: SyntheticHudAssets, library: IconLibrary, font: BitmapFont) -> None:
    from rsg.perception.hud.calibration import capture_icon
    from rsg.perception.hud.counts import CountReader
    from rsg.perception.hud.icons import IconMatcher
    from rsg.perception.hud.sprites import Interval, sample_area, sample_centres
    from rsg.perception.hud.synth import draw_item, draw_stack_overlay

    bg = Interval.solid(16, 16, (139, 139, 139))
    px = np.zeros((400, 400, 3), np.uint8)
    px[...] = 139
    true_icon = SyntheticHudAssets(seed=77).texture("item/white_bed").astype(np.float32)  # type: ignore[union-attr]
    draw_item(px, true_icon, 20, 20, 2)
    draw_stack_overlay(px, font, 20, 20, 2, 3)
    lib = IconLibrary()
    t = capture_icon(lib, px, 20, 20, 2, "minecraft:white_bed", bg, counts=CountReader(font))
    assert t is not None and t.kind is IconKind.CAPTURED
    # the captured template now recognises the same icon elsewhere
    px2 = np.zeros((400, 400, 3), np.uint8)
    px2[...] = 139
    draw_item(px2, true_icon, 60, 40, 2)
    m = IconMatcher(lib).match(sample_centres(px2, 60, 40, 16, 16, 2), sample_area(px2, 60, 40, 16, 16, 2), bg)
    assert m.state == "item" and m.item == "minecraft:white_bed"
    blank = np.full((400, 400, 3), 139, np.uint8)
    assert capture_icon(lib, blank, 20, 20, 2, "minecraft:white_bed", bg) is None
