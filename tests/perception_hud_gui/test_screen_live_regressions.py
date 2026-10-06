"""Screen-classifier regressions from the overnight live bring-up (1.16.1, Retina, practice mod).

Each test draws what the real client showed (synthetic assets, invented wording; no Mojang
content; the jar-backed variants at the end build the same scenes from the user's jar at test
time and skip without it):

* the title screen at GUI scale 3 in a 1708 x 960 window ("Auto" would be 4) read UNKNOWN: no F3
  and no hotbar verified the scale, and the screen probe only knew hotbars and menu titles;
* the hovered button ("Minecraft Realms" under the mouse) is drawn from the hovered strip, whose
  outline is white, and the button finder only knew black outlines;
* on the death screen ``ops/vision.classify`` (classifier at the shared geometry) said UNKNOWN
  while ``ScreenSource`` (which probed other scales) said DEATH: the two entry points must agree;
* the world list and the create-world screen were not modelled (UNKNOWN without a menu id); the
  world list's focused search field (white frame, black inside) must not read as a button;
* the Game Menu and the F3+Esc pause label at scale 3 on a 2880 x 1744 frame, read cold.

Every button comes back with its label, state and rectangle in frame pixels.
"""

from __future__ import annotations

import os
from typing import Callable, Mapping

import numpy as np
import pytest

from rsg.core.observation import Frame, ReadingStatus, ScreenType
from rsg.core.stamp import Stamp
from rsg.perception.gui import synth as gs
from rsg.perception.gui.classifier import Classification, ScreenClassifier
from rsg.perception.gui.layouts import GuiLayout
from rsg.perception.gui.screen import ScreenParse, ScreenReader
from rsg.perception.gui.source import ScreenSource
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import IconLibrary
from rsg.perception.hud.synth import SyntheticHudAssets
from rsg.perception.overlay.geometry import frame_key
from rsg.perception.overlay.synth import scene
from rsg.perception.text import BitmapFont, LangLexicon
from rsg.perception.text.ink import auto_gui_scale, scaled_size

GUI = GuiLayout()
Draw = Callable[[np.ndarray, int], object]


@pytest.fixture(scope="module")
def wlang(lang: dict[str, str]) -> dict[str, str]:
    return {**lang, **gs.SYNTHETIC_WORLD_LANG}


@pytest.fixture
def new_ctx(font: BitmapFont, assets: SyntheticHudAssets, wlang: dict[str, str], library: IconLibrary) -> Callable[[], HudGuiContext]:
    """A fresh context per call: every read below starts cold (no measured geometry)."""
    lex = LangLexicon(wlang)
    return lambda: HudGuiContext(font, assets, lexicon=lex, library=library)


def frame_of(px: np.ndarray, fid: int = 1) -> Frame:
    return Frame(frame_id=fid, pixels=px, wall=0.0, gui_scale=None)  # no declared scale: "Auto" fallback


def expected_rects(menu_id: str, size: tuple[int, int], scale: int, skip: tuple[str, ...] = ()) -> dict[str, tuple[int, int, int, int]]:
    w, h = size
    sw, sh = scaled_size(w, h, scale)
    menu = GUI.menu(menu_id)
    assert menu is not None
    out = {}
    for b in menu.buttons:
        if b.widget in skip:
            continue
        x, y, bw, bh = GUI.button_rect(b, sw, sh)
        out[b.widget] = (x * scale, y * scale, bw * scale, bh * scale)
    return out


def read_all(new_ctx: Callable[[], HudGuiContext], px: np.ndarray) -> tuple[Classification, ScreenParse, Classification]:
    """(ops path, ScreenSource parse, classify_frame), each from its own cold context."""
    ctx = new_ctx()
    ops = ScreenClassifier(ctx).classify(ctx.geometry(frame_of(px)))
    src = ScreenSource(new_ctx())
    r = src.read_frame(frame_of(px), Stamp(wall=0.0))
    assert r.status in (ReadingStatus.OK, ReadingStatus.LOW_CONFIDENCE)
    parse = src.last_parse
    assert parse is not None and r.value is not None and r.value.screen is parse.screen
    c, _ = ScreenClassifier(new_ctx()).classify_frame(frame_of(px))
    return ops, parse, c


def assert_agree(ops: Classification, parse: ScreenParse, c: Classification) -> None:
    got = {(x.screen, x.menu, x.gui_scale) for x in (ops, parse.classification, c)}
    assert len(got) == 1, got
    rects = {tuple((b.widget, b.label, b.rect.x, b.rect.y, b.rect.w, b.rect.h) for b in x.frame_buttons) for x in (ops, parse.classification, c)}
    assert len(rects) == 1


def button_map(parse: ScreenParse) -> dict[str, tuple[int, int, int, int]]:
    return {b.widget: (b.rect.x, b.rect.y, b.rect.w, b.rect.h) for b in parse.buttons if b.widget}


# -- the title screen below the "Auto" scale ---------------------------------------------------------------------------


@pytest.mark.parametrize("size,scale", [((1708, 960), 3), ((1708, 960), 2), ((1708, 960), 4), ((2880, 1744), 3), ((2880, 1744), 5), ((1280, 720), 2)])
def test_title_screen_at_any_gui_scale(size: tuple[int, int], scale: int, new_ctx, assets, font, wlang) -> None:
    """Live: r4_title.png (1708 x 960, GUI scale 3, Auto = 4) read UNKNOWN with no buttons."""
    assert scale <= auto_gui_scale(*size)
    px = scene(*size, seed=scale, kind="noise")
    gs.render_title_screen(px, assets, font, wlang, scale)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.TITLE and parse.geometry.scale == scale
    want = expected_rects("title", size, scale)
    assert button_map(parse) == want
    labels = {b.widget: b.label for b in parse.buttons}
    assert labels["title.singleplayer"] == wlang["menu.singleplayer"] and labels["title.realms"] == wlang["menu.online"]
    assert labels["title.quit"] == wlang["menu.quit"] and labels["title.options"] == wlang["menu.options"]
    # the clickable ones are published as widgets in frame pixels
    r = parse.to_state().widgets["title.singleplayer"]
    assert (r.x, r.y, r.w, r.h) == want["title.singleplayer"]


def test_title_screen_scale_becomes_the_shared_geometry_decision(new_ctx, assets, font, wlang) -> None:
    """The menu widgets verify the GUI scale for every reader of the frame (overlay included)."""
    ctx = new_ctx()
    px = scene(1708, 960, seed=1, kind="noise")
    gs.render_title_screen(px, assets, font, wlang, 3)
    f = frame_of(px)
    geo = ctx.overlay.geometry_for(f)
    assert (geo.scale, geo.source) == (3, "gui")
    assert ScreenReader(ctx).read(f).screen is ScreenType.TITLE
    # a later frame of the same size re-validates the cached scale from its widgets
    px2 = scene(1708, 960, seed=2, kind="noise")
    gs.render_title_screen(px2, assets, font, wlang, 3, hovered="title.multiplayer")
    assert ctx.overlay.geometry_for(frame_of(px2, 2)).scale == 3
    info = ctx.overlay.geometry_state.frame_info(frame_key(px2))
    assert info is not None and info["verified_by"] == "gui"


def test_screen_without_widgets_does_not_invent_a_scale(new_ctx) -> None:
    """Scenery alone verifies nothing: the fallback ("Auto") stays and the screen is UNKNOWN."""
    ctx = new_ctx()
    px = scene(1708, 960, seed=3, kind="noise")
    c, g = ScreenClassifier(ctx).classify_frame(frame_of(px))
    assert c.screen is ScreenType.UNKNOWN and c.menu is None and not c.frame_buttons
    assert g.scale == auto_gui_scale(1708, 960)


# -- hovered buttons ---------------------------------------------------------------------------------------------------


def test_hovered_button_is_found_and_labelled(new_ctx, assets, font, wlang) -> None:
    """Live: r1_after_savequit.png, "Minecraft Realms" under the mouse (white outline) was missed."""
    size, scale = (1708, 960), 4
    px = scene(*size, seed=4, kind="noise")
    gs.render_title_screen(px, assets, font, wlang, scale, hovered="title.realms")
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.TITLE
    assert button_map(parse) == expected_rects("title", size, scale)
    realms = next(b for b in parse.buttons if b.widget == "title.realms")
    assert realms.hovered and realms.by_label and realms.label == wlang["menu.online"]
    assert [b.widget for b in parse.buttons if b.hovered] == ["title.realms"]


@pytest.mark.parametrize("hovered", ["pause_menu.save_and_quit", "pause_menu.back_to_game", "pause_menu.options"])
def test_hovered_game_menu_button_is_still_named(hovered: str, new_ctx, assets, font, wlang) -> None:
    """A hovered dangerous button (Save and Quit) must still be identified, so the policy can refuse it."""
    size, scale = (2880, 1744), 3
    px = scene(*size, seed=5, kind="gradient")
    gs.render_pause_menu(px, assets, font, wlang, scale, hovered=hovered)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.PAUSE_MENU and parse.geometry.scale == scale
    assert button_map(parse) == expected_rects("pause_menu", size, scale)
    assert [b.widget for b in parse.buttons if b.hovered] == [hovered]


def test_focused_text_field_is_not_a_button(new_ctx, assets, font, wlang) -> None:
    """The world list's search field has a white frame like a hovered button, but a black inside."""
    size, scale = (1708, 960), 3
    px = scene(*size, seed=6)
    gs.render_select_world(px, assets, font, wlang, scale)
    _, parse, _ = read_all(new_ctx, px)
    assert len(parse.buttons) == 6
    sw, _ = scaled_size(*size, scale)
    field_y = 22 * scale
    assert all(b.rect.y != field_y for b in parse.buttons)
    assert not any(b.hovered for b in parse.buttons)


# -- death screen: both entry points agree -----------------------------------------------------------------------------


@pytest.mark.parametrize("active", [True, False])
def test_death_screen_classifier_and_source_agree(active: bool, new_ctx, assets, font, wlang) -> None:
    """Live: c1_after_pause.png ("You died!", 2880 x 1744, scale 3): the classifier at the shared
    geometry said UNKNOWN while ScreenSource said DEATH. Read cold, without F3 or a HUD."""
    size, scale = (2880, 1744), 3
    px = scene(*size, seed=7, kind="gradient")
    gs.render_death(px, assets, font, wlang, scale, "Player fell from a high place", buttons_active=active)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.DEATH and parse.geometry.scale == scale
    assert parse.classification.title == wlang["deathScreen.title"]
    assert button_map(parse) == expected_rects("death", size, scale)
    assert all(b.active is active for b in parse.buttons)
    widgets = parse.to_state().widgets
    assert ("death.respawn" in widgets) is active  # inactive buttons are reported, never published


def test_death_screen_with_hovered_respawn(new_ctx, assets, font, wlang) -> None:
    size, scale = (2880, 1744), 3
    px = scene(*size, seed=8, kind="noise")
    gs.render_death(px, assets, font, wlang, scale, None, hovered="death.respawn")
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.DEATH
    respawn = next(b for b in parse.buttons if b.widget == "death.respawn")
    assert respawn.hovered and respawn.label == wlang["deathScreen.respawn"]


# -- world list and create world ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("selected", [False, True])
def test_world_list(selected: bool, new_ctx, assets, font, wlang) -> None:
    """Live: r5_worldlist.png / r6_selected.png (1708 x 960, scale 3) were UNKNOWN with no menu id."""
    size, scale = (1708, 960), 3
    px = scene(*size, seed=9)
    gs.render_select_world(px, assets, font, wlang, scale, selected=selected)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.UNKNOWN and parse.menu == "select_world" and parse.geometry.scale == scale
    assert parse.classification.title == wlang["selectWorld.title"]
    assert button_map(parse) == expected_rects("select_world", size, scale)
    states = {b.widget: b.active for b in parse.buttons}
    assert states["select_world.create"] and states["select_world.cancel"]
    assert states["select_world.play_selected"] is selected and states["select_world.delete"] is selected
    assert set(parse.to_state().widgets) == {w for w, a in states.items() if a}


def test_world_list_reading_names_the_menu(new_ctx, assets, font, wlang) -> None:
    px = scene(1708, 960, seed=10)
    gs.render_select_world(px, assets, font, wlang, 3, selected=True)
    r = ScreenSource(new_ctx()).read_frame(frame_of(px), Stamp(wall=0.0))
    assert r.value is not None and r.value.screen is ScreenType.UNKNOWN
    assert "menu=select_world" in (r.detail or "")
    assert r.value.title is not None and r.value.title.source == "lang:selectWorld.title"


@pytest.mark.parametrize("size,scale", [((1708, 960), 3), ((2880, 1744), 4)])
def test_create_world(size: tuple[int, int], scale: int, new_ctx, assets, font, wlang) -> None:
    px = scene(*size, seed=11)
    gs.render_create_world(px, assets, font, wlang, scale, cheats=False)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.UNKNOWN and parse.menu == "create_world" and parse.geometry.scale == scale
    assert button_map(parse) == expected_rects("create_world", size, scale)
    ident = {i.widget: i for i in parse.identified}
    assert all(i.by_label for i in ident.values())
    assert ident["create_world.allow_cheats"].value == wlang["options.off"]  # "Name: value" with the colon in the key's text
    assert ident["create_world.game_mode"].value == wlang["selectWorld.gameMode.survival"]
    assert ident["create_world.create"].button.label == wlang["selectWorld.create"]


def test_world_screens_are_readable_but_not_clickable() -> None:
    """Delete / Re-Create / Create are named for the policy and diagnostics; none is on the clickable allowlist."""
    from rsg.perception.gui.widgets import known_widgets, readable_widgets

    readable = readable_widgets()
    clickable = known_widgets()
    for w in ("select_world.delete", "select_world.recreate", "select_world.play_selected", "create_world.create", "create_world.allow_cheats"):
        assert w in readable and w not in clickable


# -- Game Menu, F3+Esc and loading, read cold at scale 3 -----------------------------------------------------------------


def test_game_menu_at_scale_3_cold(new_ctx, assets, font, wlang) -> None:
    size, scale = (2880, 1744), 3
    px = scene(*size, seed=12, kind="noise")
    gs.render_pause_menu(px, assets, font, wlang, scale)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.PAUSE_MENU and parse.classification.title == wlang["menu.game"]
    assert button_map(parse) == expected_rects("pause_menu", size, scale)
    assert {b.label for b in parse.buttons} >= {wlang["menu.returnToGame"], wlang["menu.returnToMenu"]}


def test_f3esc_pause_label_alone_at_scale_3(new_ctx, font, wlang) -> None:
    """F3+Esc: only the pause label at the top (no buttons, no dim). Without F3 or a HUD on screen
    the label alone verifies the scale."""
    size, scale = (2880, 1744), 3
    px = scene(*size, seed=13, kind="gradient")
    gs.render_f3esc(px, font, wlang, scale)
    ops, parse, c = read_all(new_ctx, px)
    assert_agree(ops, parse, c)
    assert parse.screen is ScreenType.PAUSE_F3ESC and parse.geometry.scale == scale
    assert parse.classification.title == wlang["menu.paused"] and not parse.buttons


def test_loading_screen_below_auto_scale(new_ctx, font) -> None:
    """Live: r7_loading.png (world loading, 1708 x 960 at scale 3; Auto = 4) read UNKNOWN."""
    px = scene(1708, 960, seed=14)
    gs.render_loading(px, font, 3, "83%")
    ops, parse, c = read_all(new_ctx, px)
    assert ops.screen is parse.screen is c.screen is ScreenType.LOADING


# -- the same scenes from the user's jar (font, widgets.png, language table) ----------------------------------------------


@pytest.fixture(scope="module")
def jar_parts():
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar:
        pytest.skip("needs RSG__PATHS__CLIENT_JAR_PATH (the user's 1.16.1 client jar)")
    from rsg.perception.hud.textures import require_jar_textures

    tex = require_jar_textures(jar)
    font = BitmapFont.from_assets(tex.assets)
    lang: Mapping[str, str] = tex.assets.lang()
    return tex, font, lang


def jar_ctx(jar_parts) -> HudGuiContext:
    tex, font, lang = jar_parts
    return HudGuiContext(font, tex, lexicon=LangLexicon(lang), vocabulary=[])


JAR_SCENES: dict[str, tuple[tuple[int, int], int, ScreenType, str | None, Callable]] = {
    # name: (size, scale, screen, menu, draw(px, tex, font, lang, scale))
    "title_scale3": ((1708, 960), 3, ScreenType.TITLE, "title", lambda px, t, f, l, s: gs.render_title_screen(px, t, f, l, s)),
    "title_hovered_realms": ((1708, 960), 4, ScreenType.TITLE, "title", lambda px, t, f, l, s: gs.render_title_screen(px, t, f, l, s, hovered="title.realms")),
    "death_scale3": ((2880, 1744), 3, ScreenType.DEATH, "death", lambda px, t, f, l, s: gs.render_death(px, t, f, l, s, "Steve was slain by Zombie")),
    "world_list": ((1708, 960), 3, ScreenType.UNKNOWN, "select_world", lambda px, t, f, l, s: gs.render_select_world(px, t, f, l, s)),
    "create_world": ((1708, 960), 3, ScreenType.UNKNOWN, "create_world", lambda px, t, f, l, s: gs.render_create_world(px, t, f, l, s)),
    "game_menu_hovered": ((2880, 1744), 3, ScreenType.PAUSE_MENU, "pause_menu", lambda px, t, f, l, s: gs.render_pause_menu(px, t, f, l, s, hovered="pause_menu.options")),
    "f3esc_label": ((2880, 1744), 3, ScreenType.PAUSE_F3ESC, "pause_f3esc", lambda px, t, f, l, s: gs.render_f3esc(px, f, l, s)),
}


@pytest.mark.parametrize("name", sorted(JAR_SCENES))
def test_jar_scenes(name: str, jar_parts) -> None:
    tex, font, lang = jar_parts
    size, scale, screen, menu, draw = JAR_SCENES[name]
    px = scene(*size, seed=21, kind="noise")
    draw(px, tex, font, lang, scale)
    ctx = jar_ctx(jar_parts)
    ops = ScreenClassifier(ctx).classify(ctx.geometry(frame_of(px)))
    src = ScreenSource(jar_ctx(jar_parts))
    src.read_frame(frame_of(px), Stamp(wall=0.0))
    parse = src.last_parse
    assert parse is not None
    assert (parse.screen, parse.menu, parse.geometry.scale) == (screen, menu, scale), parse.classification.evidence
    assert (ops.screen, ops.menu, ops.gui_scale) == (screen, menu, scale)
    gm = GUI.menu(menu)
    assert gm is not None
    if gm.buttons:
        want = expected_rects(menu, size, scale, skip=("options.realms_notifications",))
        assert button_map(parse) == want
        assert all(b.label for b in parse.buttons if b.button.w > 20)  # every text button labelled
    if name == "title_hovered_realms":
        assert [b.widget for b in parse.buttons if b.hovered] == ["title.realms"]
